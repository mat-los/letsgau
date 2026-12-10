"""Tests for the discovery stage (Phase 7) and source statistics."""

from __future__ import annotations

import copy
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from letsgau import crawl, discovery
from letsgau.ai_runner import AiError, AiRequest, AiResult
from letsgau.config import Config, load_config
from letsgau.models import (
    Event,
    InstagramAccount,
    InstagramFile,
    Place,
    PlacesFile,
    RejectedCandidate,
    Source,
    SourceOrigin,
    SourcesFile,
    SourceStatus,
    State,
    Usage,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPO_ROOT / "tests" / "fixtures"
TODAY = date(2026, 11, 9)


def answer() -> dict[str, Any]:
    return json.loads((FIXTURES / "discovery" / "opus_answer.json").read_text(encoding="utf-8"))


@pytest.fixture
def config() -> Config:
    config = load_config(REPO_ROOT / "instance" / "config.yaml")
    sources = config.sources.model_copy(
        update={
            "whitelist_file": str(FIXTURES / "crawl" / "whitelist.yaml"),
            "blacklist_file": str(FIXTURES / "crawl" / "blacklist.yaml"),
            "flyers_file": "",
            "instagram_candidates_file": "",
        }
    )
    single_pass = config.depth.model_copy(
        update={
            "discovery_focus_passes": False,
            "discovery_places_per_request": 6,
            "crawl_sources_per_request": 0,
        }
    )
    return config.model_copy(update={"sources": sources, "depth": single_pass})


@pytest.fixture
def thorough(config: Config) -> Config:
    """The instance's depth settings: three focus passes, two municipalities per call."""
    depth = load_config(REPO_ROOT / "instance" / "config.yaml").depth
    return config.model_copy(update={"depth": depth})


def with_candidates(config: Config, tmp_path: Path, entries: list[dict[str, Any]]) -> Config:
    """The config with an Instagram candidates file (as the scheduled lookup session writes)."""
    listing = tmp_path / "candidates.yaml"
    listing.write_text(json.dumps(entries), encoding="utf-8")  # JSON is valid YAML
    sources = config.sources.model_copy(update={"instagram_candidates_file": str(listing)})
    return config.model_copy(update={"sources": sources})


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    names = [
        ("Schongau", None),
        ("Peiting", None),
        ("Herzogsägmühle", "Peiting"),
        ("Altenstadt", None),
        ("Steingaden", None),
        ("Rottenbuch", None),
        ("Burggen", None),
        ("Denklingen", None),
    ]
    places = [
        Place(
            name=n,
            osm_id=f"node/{i}",
            place_type="village",
            lat=47.8,
            lon=10.9,
            drive_time_minutes=float(i),
            municipality=m or n,
        )
        for i, (n, m) in enumerate(names)
    ]
    pf = PlacesFile(
        fingerprint="sha256:x",
        generated_at="2026-11-08T04:00:00Z",
        center={"lat": 47.8, "lon": 10.9},
        drive_time_minutes=30,
        place_types=["village"],
        places=places,
    )
    (d / "places.json").write_text(pf.model_dump_json(), encoding="utf-8")
    return d


class FakeRunner:
    """Answers the passes in order."""

    def __init__(self, answers: list[dict[str, Any]] | None = None, fail: bool = False) -> None:
        self.answers = answers
        self.fail = fail
        self.requests: list[AiRequest] = []

    def run(self, request: AiRequest) -> AiResult:
        if self.fail:
            self.requests.append(request)
            raise AiError("claude failed")
        self.requests.append(request)
        data = answer() if self.answers is None else self.answers[len(self.requests) - 1]
        return AiResult(
            data=copy.deepcopy(data), usage=Usage(requests=1, web_searches=6, duration_s=60)
        )


# --- acceptance #24: Opus run extends sources.json and writes suggested.md ------------------


def test_discovery_extends_sources_and_writes_suggestions(
    config: Config, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeRunner(
        answers=[answer(), {"sources": [], "blacklist_candidates": [], "notes": ""}]
    )
    result = discovery.run(config, runner=runner, data_dir=data_dir, today=TODAY)

    # 7 municipalities (Herzogsägmühle belongs to Peiting) in batches of 6 -> 2 Opus calls
    assert [r.model for r in runner.requests] == ["claude-sonnet-5-5"] * 2
    assert runner.requests[0].blocked_domains == ["example-spam.de"]
    prompt = runner.requests[0].prompt
    assert "- Peiting (including Herzogsägmühle)" in prompt
    assert "https://www.schongau.de/veranstaltungen" in prompt  # whitelist is known already

    stored = SourcesFile.model_validate_json((data_dir / "sources.json").read_text("utf-8"))
    by_url = {s.url: s for s in stored.sources}
    pfaffenwinkel = by_url["https://veranstaltungen.pfaffen-winkel.de/schongau/"]
    assert pfaffenwinkel.origin is SourceOrigin.DISCOVERY and pfaffenwinkel.rating == 5
    assert pfaffenwinkel.update_frequency == "weekly" and pfaffenwinkel.first_seen == TODAY
    assert by_url["https://www.ecpeiting.de/spielplan"].places == ["Peiting"]  # district resolved
    assert by_url["https://www.schongau.de/veranstaltungen"].origin is SourceOrigin.WHITELIST
    assert not any("example-spam.de" in u for u in by_url)  # blacklist wins
    assert not any(u == "not a url" for u in by_url)
    assert len(result.added) == 3
    state = State.model_validate_json((data_dir / "state.json").read_text("utf-8"))
    assert state.last_usage["discovery"].requests == 2

    suggested = (data_dir / "suggested.md").read_text(encoding="utf-8")
    assert "## Whitelist candidates" in suggested
    assert '- url: "https://veranstaltungen.pfaffen-winkel.de/schongau/"' in suggested
    assert '  places: ["Schongau"]' in suggested
    assert '- domain: "eventfinder-copy.example"' in suggested
    assert '- domain: "reaktor-sog.de"' in suggested  # rated 1
    assert "The Schongau town calendar is loaded with JavaScript." in capsys.readouterr().out
    assert result.notes == ["batch 1: The Schongau town calendar is loaded with JavaScript."]


def test_a_source_outside_the_municipalities_gets_no_places(config: Config, data_dir: Path) -> None:
    # a page in a neighbouring town, or one the AI could not tie to a municipality, must not
    # inherit the places of the batch: the crawl would read it for the wrong places
    data = answer()
    data["sources"] = [
        {**data["sources"][0], "url": "https://elsewhere.example/a", "places": ["Weilheim"]},
        {**data["sources"][0], "url": "https://elsewhere.example/b", "places": []},
    ]
    result = discovery.run(
        config, runner=FakeRunner(answers=[data, data]), data_dir=data_dir, today=TODAY
    )
    by_url = {s.url: s for s in result.sources.sources}
    assert by_url["https://elsewhere.example/a"].places == []
    assert by_url["https://elsewhere.example/b"].places == []
    assert discovery.known_sources_for(result.sources, ["Schongau", "Peiting"]) == []


def test_second_discovery_rerates_and_keeps_stats(config: Config, data_dir: Path) -> None:
    discovery.run(config, runner=FakeRunner(), data_dir=data_dir, today=TODAY)
    path = data_dir / "sources.json"
    stored = SourcesFile.model_validate_json(path.read_text("utf-8"))
    stored.sources = [
        s.model_copy(update={"hits": 7}) if "ecpeiting" in s.url else s for s in stored.sources
    ]
    path.write_text(stored.model_dump_json(), encoding="utf-8")

    second = answer()
    second["sources"][1]["rating"] = 3
    later = date(2026, 12, 1)
    result = discovery.run(
        config, runner=FakeRunner(answers=[second, second]), data_dir=data_dir, today=later
    )
    club = next(s for s in result.sources.sources if "ecpeiting" in s.url)
    assert club.rating == 3 and club.hits == 7 and club.first_seen == TODAY
    assert club.last_checked == later
    assert result.added == []


def test_dry_run_writes_nothing(config: Config, data_dir: Path) -> None:
    discovery.run(
        config, runner=FakeRunner(), data_dir=data_dir, today=TODAY, dry_run=True, limit_places=2
    )
    assert not (data_dir / "sources.json").exists()
    assert not (data_dir / "suggested.md").exists()


def test_all_batches_failing_raises(config: Config, data_dir: Path) -> None:
    with pytest.raises(discovery.DiscoveryError, match="every discovery batch failed"):
        discovery.run(config, runner=FakeRunner(fail=True), data_dir=data_dir, today=TODAY)


def test_blacklisted_existing_source_is_marked(config: Config, data_dir: Path) -> None:
    discovery.run(config, runner=FakeRunner(), data_dir=data_dir, today=TODAY)
    path = data_dir / "sources.json"
    stored = SourcesFile.model_validate_json(path.read_text("utf-8"))
    spam = stored.sources[0].model_copy(
        update={"url": "https://sub.example-spam.de/x", "domain": "sub.example-spam.de"}
    )
    stored.sources.append(spam)
    path.write_text(stored.model_dump_json(), encoding="utf-8")
    result = discovery.run(config, runner=FakeRunner(), data_dir=data_dir, today=TODAY)
    marked = next(s for s in result.sources.sources if "example-spam" in s.url)
    assert marked.status is SourceStatus.BLACKLISTED


# --- focus passes (thorough discovery) ---------------------------------------------------------


def coverage_answer(municipality: str, focus: str) -> dict[str, Any]:
    data: dict[str, Any] = {"sources": [], "blacklist_candidates": [], "notes": ""}
    # a café seen in the pass (stored for the scheduled Instagram lookup session)
    data["venues_seen"] = [{"name": f"Café {municipality}", "places": [], "website": ""}]
    data["coverage"] = [
        {"municipality": municipality, "category": f"{focus} a", "status": "found", "note": ""},
        {
            "municipality": municipality,
            "category": f"{focus} b",
            "status": "nothing_found",
            "note": "searched 3 queries",
        },
    ]
    return data


def test_focus_passes_run_three_calls_per_batch(
    thorough: Config, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = answer()
    first["coverage"] = []
    answers = [first] + [coverage_answer("Peiting", f.id) for f in discovery.FOCUSES[1:]]
    answers += [coverage_answer("Altenstadt", "x")] * 9
    runner = FakeRunner(answers=answers)
    result = discovery.run(thorough, runner=runner, data_dir=data_dir, today=TODAY)

    # 7 municipalities in batches of 2 -> 4 batches x 3 passes
    assert len(runner.requests) == 12
    official, clubs, venues = (r.prompt for r in runner.requests[:3])
    assert "## Focus of this pass: official and regional calendars" in official
    assert '- "Schongau Veranstaltungskalender"' in official
    assert '- "Peiting Vereine Verzeichnis"' in official
    assert "Herzogsägmühle" in official and "Altenstadt" not in official
    assert '- "Peiting Feuerwehr Termine"' in clubs
    assert '- "Schongau Christkindlmarkt OR Weihnachtsmarkt"' in venues
    # the second pass knows what the first one found
    assert "https://veranstaltungen.pfaffen-winkel.de/schongau/" in clubs
    assert "https://veranstaltungen.pfaffen-winkel.de/schongau/" not in official
    assert "coverage" in runner.requests[0].schema["properties"]
    assert runner.requests[0].max_searches == 250 // 12  # the 12 passes share it

    assert len(result.coverage) == 2 * 11
    gaps = [c for c in result.coverage if c.status == "nothing_found"]
    assert gaps[0].municipality == "Peiting" and gaps[0].focus == "clubs"
    suggested = (data_dir / "suggested.md").read_text(encoding="utf-8")
    assert "## Coverage" in suggested and "### Peiting" in suggested
    assert "| clubs | clubs b | **nothing found** | searched 3 queries |" in suggested
    assert "coverage: 11 categories found, 11 gaps" in capsys.readouterr().out


def test_focus_passes_spread_the_search_budget(thorough: Config, data_dir: Path) -> None:
    config = thorough.model_copy(
        update={"limits": thorough.limits.model_copy(update={"max_web_searches_per_run": 40})}
    )
    runner = FakeRunner(answers=[coverage_answer("Schongau", "x")] * 12)
    result = discovery.run(config, runner=runner, data_dir=data_dir, today=TODAY, limit_places=2)
    # 1 batch, 3 passes: 40 // 3, (40 - 6) // 2, 40 - 12
    assert [r.max_searches for r in runner.requests] == [13, 17, 20]
    assert not result.warnings


def test_runtime_limit_skips_later_passes(thorough: Config, data_dir: Path) -> None:
    ticks = iter([0, 0, 10_000, 10_000])
    runner = FakeRunner(answers=[coverage_answer("Schongau", "x")] * 12)
    result = discovery.run(
        thorough,
        runner=runner,
        data_dir=data_dir,
        today=TODAY,
        limit_places=2,
        clock=lambda: next(ticks, 10_000),
    )
    assert len(runner.requests) == 1
    assert "batch 1 (clubs): skipped, max_runtime_minutes reached" in result.warnings


# --- events stage integration -----------------------------------------------------------------


def _event(url: str, place: str = "Herzogsägmühle") -> Event:
    return Event.model_validate(
        {
            "id": "2026-11-20-x",
            "title": {"de": "X", "en": "X"},
            "description": {"de": "d", "en": "d"},
            "venue": {"place": place},
            "schedule": {"start_date": "2026-11-20"},
            "primary_tag": "sports",
            "tags": ["sports"],
            "sources": [
                {"url": url, "primary": True, "first_seen": "2026-11-09", "last_seen": "2026-11-09"}
            ],
            "first_seen": "2026-11-09",
            "last_verified": "2026-11-09",
        }
    )


def test_record_hits_counts_and_adds_crawl_sources(config: Config, data_dir: Path) -> None:
    discovery.run(config, runner=FakeRunner(), data_dir=data_dir, today=TODAY)
    sources = discovery.load_sources(data_dir)
    events = [
        _event("https://www.ecpeiting.de/spielplan/2026-11-20"),  # under a known URL
        _event("https://ecpeiting.de/spielplan"),  # same source without www
        _event("https://www.kreisbote.de/lokales/schongau/x"),  # unknown -> origin crawl
        _event("https://example-spam.de/y"),  # blacklisted -> never added
    ]
    municipality = {"Herzogsägmühle": "Peiting"}
    updated = discovery.record_hits(sources, events, municipality, ["example-spam.de"], TODAY)
    by_url = {s.url: s for s in updated.sources}
    assert by_url["https://www.ecpeiting.de/spielplan"].hits == 2
    assert by_url["https://www.ecpeiting.de/spielplan"].last_hit == TODAY
    kreisbote = by_url["https://www.kreisbote.de/"]
    assert kreisbote.origin is SourceOrigin.CRAWL and kreisbote.places == ["Peiting"]
    assert kreisbote.hits == 1
    assert not any("example-spam" in u for u in by_url)


def test_known_sources_for_batch() -> None:
    discovered = discovery.Source(
        url="https://cal.example/peiting",
        domain="cal.example",
        places=["Peiting"],
        origin=SourceOrigin.DISCOVERY,
        rating=4,
        first_seen=TODAY,
    )
    weak = discovered.model_copy(update={"url": "https://weak.example", "rating": 2})
    busy = weak.model_copy(update={"url": "https://busy.example", "hits": 5})
    elsewhere = discovered.model_copy(update={"url": "https://other.example", "places": ["X"]})
    file = SourcesFile(
        updated_at="2026-11-09T00:00:00Z", sources=[discovered, weak, busy, elsewhere]
    )
    picked = discovery.known_sources_for(file, ["Peiting"])
    assert [s.url for s in picked] == ["https://cal.example/peiting", "https://busy.example"]


def test_crawl_prompt_lists_known_sources_and_counts_hits(config: Config, data_dir: Path) -> None:
    discovery.run(config, runner=FakeRunner(), data_dir=data_dir, today=TODAY)

    class CrawlRunner:
        def __init__(self) -> None:
            self.requests: list[AiRequest] = []

        def run(self, request: AiRequest) -> AiResult:
            self.requests.append(request)
            if request.step == "merge":
                return AiResult(data={"pairs": [], "excluded": []}, usage=Usage())
            event = {
                "ref": "e1",
                "parent_ref": None,
                "title": {"de": "EC Peiting – EV Füssen", "en": "EC Peiting vs EV Füssen"},
                "description": {"de": "Derby.", "en": "Derby."},
                "venue": {"name": None, "place": "Peiting", "address": None},
                "schedule": {
                    "start_date": "2026-11-13",
                    "end_date": None,
                    "start_time": "20:00",
                    "end_time": None,
                    "all_day": False,
                    "dates": None,
                    "opening_hours": None,
                },
                "primary_tag": "sports",
                "tags": ["sports"],
                "status": "scheduled",
                "postponed_to_date": None,
                "sources": [{"url": "https://www.ecpeiting.de/spielplan", "primary": True}],
            }
            events = [event] if "Peiting" in request.prompt else []
            return AiResult(
                data={"events": events, "checked_sources": [], "notes": ""}, usage=Usage(requests=1)
            )

    runner = CrawlRunner()
    crawl.run(config, runner=runner, data_dir=data_dir, today=TODAY)
    first = runner.requests[0].prompt
    assert "These sources are known to list events here; check them too:" in first
    assert "https://www.ecpeiting.de/spielplan (EC Peiting schedule)" in first
    stored = discovery.load_sources(data_dir)
    club = next(s for s in stored.sources if "ecpeiting" in s.url)
    assert club.hits == 1
    assert (club.last_result, club.last_swept, club.empty_runs) == ("events", TODAY, 0)


def _source(url: str, **extra: Any) -> Source:
    data: dict[str, Any] = {
        "url": url,
        "domain": discovery.domain_of(url),
        "places": ["Peiting"],
        "origin": SourceOrigin.DISCOVERY,
        "rating": 4,
        "first_seen": TODAY,
    }
    return Source(**(data | extra))


def test_pagination_variants_are_one_source(tmp_path: Path) -> None:
    a = "https://rce.example/output.php?id=1&os=0&send=foo"
    b = "https://rce.example/output.php?id=1&os=10&send=foo"
    assert discovery.normalize_url(a) == discovery.normalize_url(b)
    assert discovery.normalize_url("https://x.example/?page_id=83") != discovery.normalize_url(
        "https://x.example/?page_id=84"
    )
    file = SourcesFile(
        updated_at="2026-11-09T00:00:00Z",
        sources=[_source(a, hits=46, rating=5), _source(b, hits=37, rating=None, places=["X"])],
    )
    discovery.save_sources(file, tmp_path)
    loaded = discovery.load_sources(tmp_path)
    assert loaded is not None and len(loaded.sources) == 1
    merged = loaded.sources[0]
    assert (merged.url, merged.hits, merged.rating, merged.places) == (a, 83, 5, ["Peiting", "X"])


def test_sources_without_events_become_dormant_and_come_back() -> None:
    url = "https://quiet.example/termine"
    file = SourcesFile(updated_at="2026-11-09T00:00:00Z", sources=[_source(url)])
    newly: list[str] = []
    days = [TODAY, TODAY + timedelta(days=3), TODAY + timedelta(days=discovery.DORMANT_MIN_DAYS)]
    for run, day in enumerate(days):
        result = "unreachable" if run == 0 else "empty"
        updated, newly = discovery.record_sweeps(file, {url: result}, day)
        assert updated is not None
        file = updated
    source = file.sources[0]
    assert source.status is SourceStatus.DORMANT and newly == [url]
    assert (source.empty_runs, source.last_result) == (discovery.DORMANT_AFTER_RUNS, "empty")
    assert source.empty_since == TODAY
    # left out of the sweeps until the retry pause is over
    assert discovery.known_sources_for(file, ["Peiting"], today=days[-1] + timedelta(days=1)) == []
    later = days[-1] + timedelta(days=discovery.DORMANT_RETRY_DAYS)
    assert [s.url for s in discovery.known_sources_for(file, ["Peiting"], today=later)] == [url]
    updated, newly = discovery.record_sweeps(file, {url: "events"}, later)
    assert updated is not None and newly == []
    assert (updated.sources[0].status, updated.sources[0].empty_runs) == (SourceStatus.ACTIVE, 0)
    assert updated.sources[0].empty_since is None


def test_runs_close_together_do_not_pause_a_source() -> None:
    url = "https://new.example/termine"
    file = SourcesFile(updated_at="2026-11-09T00:00:00Z", sources=[_source(url)])
    for day in (TODAY, TODAY, TODAY + timedelta(days=1), TODAY + timedelta(days=4)):
        updated, newly = discovery.record_sweeps(file, {url: "empty"}, day)
        assert updated is not None and newly == []
        file = updated
    source = file.sources[0]
    assert (source.status, source.empty_runs, source.empty_since) == (
        SourceStatus.ACTIVE,
        4,
        TODAY,
    )
    # the next empty run a week after the first one pauses it
    updated, newly = discovery.record_sweeps(file, {url: "empty"}, TODAY + timedelta(days=7))
    assert updated is not None and newly == [url]


def test_a_source_paused_by_a_short_streak_is_read_again() -> None:
    """Files written before ``empty_since``: three runs within a day paused a new source."""
    url = "https://paused.example/termine"
    paused = _source(
        url,
        status=SourceStatus.DORMANT,
        empty_runs=3,
        last_swept=TODAY + timedelta(days=1),
        last_result="empty",
    )
    file = SourcesFile(updated_at="2026-11-09T00:00:00Z", sources=[paused])
    next_run = TODAY + timedelta(days=3)
    assert [s.url for s in discovery.known_sources_for(file, ["Peiting"], today=next_run)] == [url]
    updated, newly = discovery.record_sweeps(file, {url: "empty"}, next_run)
    assert updated is not None and newly == []
    assert (updated.sources[0].status, updated.sources[0].empty_since) == (
        SourceStatus.ACTIVE,
        TODAY,  # first_seen stands in for the start of the streak
    )
    # an old source paused after a long streak stays paused
    old = paused.model_copy(update={"first_seen": TODAY - timedelta(days=60)})
    file = SourcesFile(updated_at="2026-11-09T00:00:00Z", sources=[old])
    assert discovery.known_sources_for(file, ["Peiting"], today=next_run) == []


def test_whitelist_sources_are_never_dormant() -> None:
    url = "https://trusted.example/kalender"
    file = SourcesFile(
        updated_at="2026-11-09T00:00:00Z",
        sources=[_source(url, origin=SourceOrigin.WHITELIST, empty_runs=5)],
    )
    updated, newly = discovery.record_sweeps(file, {url: "empty"}, TODAY)
    assert updated is not None and newly == []
    assert updated.sources[0].status is SourceStatus.ACTIVE


# --- Instagram accounts ---------------------------------------------------------------------


def test_discovery_collects_instagram_accounts(thorough: Config, data_dir: Path) -> None:
    known = InstagramFile(
        updated_at="2026-11-01T00:00:00Z",
        accounts={
            "loewenhof.test": InstagramAccount(
                origin="whitelist", places=["Schongau"], first_seen=date(2026, 11, 1)
            )
        },
    )
    (data_dir / "instagram.json").write_text(known.model_dump_json(), encoding="utf-8")
    first = coverage_answer("Schongau", "official")
    first["instagram_accounts"] = [
        {"username": "@Cafe.Test", "name": "Café Test", "places": ["Herzogsägmühle"]},
        {"username": "https://www.instagram.com/bar.test/", "name": "Bar", "places": []},
        {"username": "loewenhof.test", "name": "Löwenhof", "places": ["Peiting"]},
        {"username": "not a handle!", "name": "x", "places": []},
    ]
    runner = FakeRunner(answers=[first] + [coverage_answer("Peiting", "x")] * 11)

    def graph(url: str) -> dict[str, Any]:  # both profiles name their place
        fields = parse_qs(urlsplit(url).query)["fields"][0]
        username = fields.split("username(")[1].split(")")[0]
        return {"business_discovery": {"username": username, "biography": "Peiting, Schongau"}}

    from letsgau import instagram

    env = {instagram.TOKEN_ENV: "t", instagram.USER_ENV: "178"}
    result = discovery.run(
        thorough, runner=runner, data_dir=data_dir, today=TODAY, graph_get=graph, env=env
    )

    request = runner.requests[0]
    assert "instagram_accounts" in request.schema["properties"]
    assert 'In "instagram_accounts", list' in request.prompt
    venues = runner.requests[2].prompt
    assert "announce their events only on Instagram" in venues
    assert '- "site:instagram.com Schongau café"' in venues
    assert '- "site:instagram.com Peiting bar club party"' in venues
    assert "announce their events only on Instagram" not in request.prompt  # venues pass only
    assert result.instagram_added == ["cafe.test", "bar.test"]
    stored = InstagramFile.model_validate_json((data_dir / "instagram.json").read_text("utf-8"))
    assert stored.accounts["cafe.test"].origin == "mined"
    assert stored.accounts["cafe.test"].places == ["Peiting"]  # district resolved
    assert stored.accounts["cafe.test"].first_seen == TODAY
    assert stored.accounts["bar.test"].places == ["Schongau", "Peiting"]  # the batch
    assert stored.accounts["loewenhof.test"].origin == "whitelist"  # known: untouched
    assert stored.accounts["loewenhof.test"].places == ["Schongau"]


def test_discovery_without_instagram(config: Config, data_dir: Path) -> None:
    config = config.model_copy(
        update={"sources": config.sources.model_copy(update={"instagram_file": ""})}
    )
    runner = FakeRunner(answers=[answer(), {"sources": [], "blacklist_candidates": []}])
    result = discovery.run(config, runner=runner, data_dir=data_dir, today=TODAY)
    assert "instagram_accounts" not in runner.requests[0].schema["properties"]
    assert "instagram_accounts" not in runner.requests[0].prompt
    assert result.instagram_cache is None
    assert not (data_dir / "instagram.json").exists()


def test_discovery_dry_run_keeps_instagram_file(config: Config, data_dir: Path) -> None:
    data = answer()
    data["instagram_accounts"] = [{"username": "cafe.test", "name": "Café", "places": []}]
    discovery.run(
        config,
        runner=FakeRunner(answers=[data]),
        data_dir=data_dir,
        today=TODAY,
        dry_run=True,
        limit_places=2,
    )
    assert not (data_dir / "instagram.json").exists()


def test_recently_checked_sources_are_only_listed(config: Config, data_dir: Path) -> None:
    def source(url: str, **extra: Any) -> Source:
        return Source(
            url=url,
            domain=discovery.domain_of(url),
            places=["Schongau"],
            origin=SourceOrigin.DISCOVERY,
            rating=4,
            first_seen=date(2026, 1, 1),
            **extra,
        )

    known = [
        source("https://fresh.example/", last_checked=TODAY - timedelta(days=30)),
        source("https://hit.example/", last_checked=date(2026, 1, 1), last_hit=TODAY),
        source("https://stale.example/", last_checked=date(2026, 1, 1)),
        source("https://never.example/"),
    ]
    assert [discovery.is_fresh(s, TODAY) for s in known] == [True, True, False, False]
    sources = SourcesFile(updated_at="2026-11-01T00:00:00Z", sources=known)
    (data_dir / "sources.json").write_text(sources.model_dump_json(), encoding="utf-8")
    runner = FakeRunner(answers=[{"sources": [], "blacklist_candidates": [], "notes": ""}])
    discovery.run(config, runner=runner, data_dir=data_dir, today=TODAY, limit_places=1)
    prompt = runner.requests[0].prompt
    listed, recheck = prompt.split("## Known sources to check again")
    assert "Do\nnot open them" in listed or "Do not open them" in listed.replace("\n", " ")
    assert "https://fresh.example/" in listed and "https://hit.example/" in listed
    assert "https://stale.example/" in recheck and "https://never.example/" in recheck
    assert "https://fresh.example/" not in recheck


def test_social_media_is_never_a_source(config: Config, data_dir: Path) -> None:
    stale = Source(
        url="https://www.instagram.com/",
        domain="instagram.com",
        places=["Schongau"],
        origin=SourceOrigin.CRAWL,
        first_seen=TODAY,
    )
    sources = SourcesFile(updated_at="2026-11-12T00:00:00Z", sources=[stale])
    events = [
        _event("https://www.instagram.com/p/DfWnAnTqVBX/", "Schongau"),  # an Instagram post
        _event("https://m.facebook.com/events/123", "Schongau"),
    ]
    updated = discovery.record_hits(sources, events, {}, [], TODAY)
    assert updated.sources == []  # nothing added, the stale entry removed

    (data_dir / "sources.json").write_text(sources.model_dump_json(), encoding="utf-8")
    data = answer()
    data["sources"].append({**data["sources"][0], "url": "https://www.facebook.com/cafe.test"})
    discovery.run(
        config, runner=FakeRunner(answers=[data, {"sources": []}]), data_dir=data_dir, today=TODAY
    )
    stored = discovery.load_sources(data_dir)
    assert stored is not None
    assert not any(discovery.is_social(s.url) for s in stored.sources)


def test_instagram_candidates_are_checked_against_their_profile(
    thorough: Config, data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from letsgau import instagram

    known = InstagramFile(
        updated_at="2026-11-01T00:00:00Z",
        rejected={"old.wrong": RejectedCandidate(checked=TODAY - timedelta(days=10))},
    )
    (data_dir / "instagram.json").write_text(known.model_dump_json(), encoding="utf-8")
    config = with_candidates(
        thorough,
        tmp_path,
        [
            {"username": "jeanscafe", "name": "Jeanscafe", "places": ["Schongau"]},
            {"username": "@Cafe.Abroad", "name": "Café", "places": ["Schongau"]},
            {"username": "bar.site", "name": "Bar", "website": "https://bar-site.de/"},
            {"username": "private.one", "name": "Pub", "places": ["Herzogsägmühle"]},
            {"username": "old.wrong", "name": "Old", "places": ["Schongau"]},
        ],
    )
    runner = FakeRunner(answers=[coverage_answer("Schongau", "x")] * 12)

    def profile(username: str, **fields: str) -> dict[str, Any]:
        return {"business_discovery": {"username": username, **fields}}

    asked: list[str] = []

    def graph(url: str) -> dict[str, Any]:
        fields = parse_qs(urlsplit(url).query)["fields"][0]
        username = fields.split("username(")[1].split(")")[0]
        asked.append(username)
        return {
            "jeanscafe": profile("jeanscafe", biography="Café am Marienplatz in Schongau"),
            "cafe.abroad": profile("cafe.abroad", biography="Best coffee in Philadelphia"),
            "bar.site": profile("bar.site", website="https://www.bar-site.de"),
        }.get(username, {"error": {"message": "Invalid user id", "code": 110}})

    env = {instagram.TOKEN_ENV: "t", instagram.USER_ENV: "178"}
    result = discovery.run(
        config, runner=runner, data_dir=data_dir, today=TODAY, graph_get=graph, env=env
    )
    assert len(runner.requests) == 12  # the passes only
    assert "venues_seen" in runner.requests[2].schema["properties"]
    assert asked == ["jeanscafe", "cafe.abroad", "bar.site", "private.one"]  # old.wrong: recent
    assert result.instagram_added == ["jeanscafe", "bar.site"]
    stored = InstagramFile.model_validate_json((data_dir / "instagram.json").read_text("utf-8"))
    assert stored.accounts["jeanscafe"].origin == "mined"
    assert stored.accounts["jeanscafe"].places == ["Schongau"]
    assert "Peiting" in stored.accounts["bar.site"].places  # none given: every municipality
    assert stored.rejected["cafe.abroad"].reason == "profile does not name the place"
    assert stored.rejected["private.one"].reason == "not_business"
    assert "rejected: cafe.abroad, private.one" in capsys.readouterr().out


def test_district_names_count_for_the_profile_check(
    thorough: Config, data_dir: Path, tmp_path: Path
) -> None:
    from letsgau import instagram

    config = with_candidates(
        thorough, tmp_path, [{"username": "hsm.cafe", "name": "Café", "places": ["Peiting"]}]
    )
    answers = [coverage_answer("Schongau", "x")] * 12
    bio = {"business_discovery": {"username": "hsm.cafe", "biography": "Café in Herzogsägmühle"}}
    result = discovery.run(
        config,
        runner=FakeRunner(answers=answers),
        data_dir=data_dir,
        today=TODAY,
        graph_get=lambda url: bio,
        env={instagram.TOKEN_ENV: "t", instagram.USER_ENV: "178"},
    )
    assert result.instagram_added == ["hsm.cafe"]


def test_candidates_without_token_are_not_checked(
    thorough: Config, data_dir: Path, tmp_path: Path
) -> None:
    config = with_candidates(thorough, tmp_path, [{"username": "jeanscafe", "name": "Jeanscafe"}])
    runner = FakeRunner(answers=[coverage_answer("Schongau", "x")] * 12)
    result = discovery.run(config, runner=runner, data_dir=data_dir, today=TODAY, env={})
    assert result.instagram_added == []
    assert any("candidate account(s) not checked" in w for w in result.warnings)


def test_unread_mined_accounts_are_checked_and_dropped_if_foreign(
    thorough: Config, data_dir: Path
) -> None:
    from letsgau import instagram

    def account(**extra: Any) -> InstagramAccount:
        return InstagramAccount(origin="mined", places=["Schongau"], first_seen=TODAY, **extra)

    known = InstagramFile(
        updated_at="2026-11-12T00:00:00Z",
        accounts={
            "schongau": account(),  # generic name, never read: checked
            "stadt.schongau": account(),
            "reaktor_sog": account(status="active", last_checked=TODAY),  # read already: kept
            "listed.one": InstagramAccount(origin="whitelist", first_seen=TODAY),
        },
    )
    (data_dir / "instagram.json").write_text(known.model_dump_json(), encoding="utf-8")
    profiles = {
        "schongau": {"username": "schongau", "biography": "Gemeinde im Kanton Luzern"},
        "stadt.schongau": {"username": "stadt.schongau", "name": "Stadt Schongau"},
    }
    asked: list[str] = []

    def graph(url: str) -> dict[str, Any]:
        fields = parse_qs(urlsplit(url).query)["fields"][0]
        username = fields.split("username(")[1].split(")")[0]
        asked.append(username)
        return {"business_discovery": profiles[username]}

    discovery.run(
        thorough,
        runner=FakeRunner(answers=[coverage_answer("Schongau", "x")] * 12),
        data_dir=data_dir,
        today=TODAY,
        graph_get=graph,
        env={instagram.TOKEN_ENV: "t", instagram.USER_ENV: "178"},
    )
    assert sorted(asked) == ["schongau", "stadt.schongau"]
    stored = InstagramFile.model_validate_json((data_dir / "instagram.json").read_text("utf-8"))
    assert set(stored.accounts) == {"stadt.schongau", "reaktor_sog", "listed.one"}
    assert stored.rejected["schongau"].reason == "profile does not name the place"


def test_discovery_stores_venues_and_checks_the_candidates_file(
    config: Config, data_dir: Path, tmp_path: Path
) -> None:
    from letsgau import instagram

    listing = tmp_path / "candidates.yaml"
    listing.write_text(
        "- username: jeanscafe\n  name: Jeanscafe\n  places: [Schongau]\n- username: no-handle!\n",
        encoding="utf-8",
    )
    config = config.model_copy(
        update={
            "sources": config.sources.model_copy(update={"instagram_candidates_file": str(listing)})
        }
    )
    data = answer()
    data["venues_seen"] = [{"name": "Jeanscafe", "places": ["Schongau"], "website": ""}]
    bio = {"business_discovery": {"username": "jeanscafe", "biography": "Schongau"}}
    runner = FakeRunner(answers=[data, {"sources": []}])
    result = discovery.run(
        config,
        runner=runner,
        data_dir=data_dir,
        today=TODAY,
        graph_get=lambda url: bio,
        env={instagram.TOKEN_ENV: "t", instagram.USER_ENV: "178"},
    )
    assert result.instagram_added == ["jeanscafe"]
    stored = InstagramFile.model_validate_json((data_dir / "instagram.json").read_text("utf-8"))
    assert stored.venues["Jeanscafe"].places == ["Schongau"]
    assert stored.venues["Jeanscafe"].first_seen == TODAY
