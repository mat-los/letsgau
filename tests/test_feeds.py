"""Tests for the machine-readable outputs (Phase 5): JSON-LD, llms.txt, JSON, ICS, sitemap."""

from __future__ import annotations

import html
import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from letsgau import build
from letsgau.config import Config, load_config
from letsgau.models import EventsFile

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "instance" / "config.yaml"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "site" / "events.json"
NOW = datetime(2026, 11, 13, 20, 0, tzinfo=UTC)


def public_config(indexing: bool = True, goatcounter: str = "letsgau") -> Config:
    """The instance config with ``site.indexing`` and ``site.goatcounter`` set explicitly."""
    config = load_config(CONFIG_PATH)
    site = config.site.model_copy(update={"indexing": indexing, "goatcounter": goatcounter})
    return config.model_copy(update={"site": site})


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("feeds")
    (root / "data").mkdir()
    shutil.copy(FIXTURE, root / "data" / "events.json")
    build.build(public_config(), data_dir=root / "data", site_dir=root / "site", now=NOW)
    return root / "site"


def ld_graph(site: Path, rel: str) -> list[dict]:
    text = (site / rel / "index.html").read_text(encoding="utf-8")
    match = re.search(r'<script type="application/ld\+json">(.*?)</script>', text, re.S)
    assert match
    return json.loads(match.group(1))["@graph"]


# --- acceptance #18: JSON-LD ------------------------------------------------------------


def test_json_ld_has_one_event_per_main_event(site: Path) -> None:
    graph = ld_graph(site, "de/2026-11-14")
    assert len(graph) == 99  # program items are subEvents
    for item in graph:
        assert item["@type"] == "Event"
        assert item["name"] and item["startDate"] and item["description"]
        assert item["location"]["@type"] == "Place"
        assert item["location"]["address"]["addressLocality"]
        assert item["eventStatus"].startswith("https://schema.org/Event")
        assert item["url"].startswith("https://letsgau.de/de/2026-11-14/#")
        assert item["endDate"][:10] >= item["startDate"][:10]
        assert "image" not in item  # events have no image of their own


def test_json_ld_status_times_and_program(site: Path) -> None:
    graph = {i["name"]: i for i in ld_graph(site, "de/2026-11-14")}
    timed = next(i for i in graph.values() if "T" in i["startDate"])
    assert timed["startDate"].endswith("+01:00")  # Europe/Berlin in November
    statuses = {i["eventStatus"] for i in graph.values()}
    assert "https://schema.org/EventCancelled" in statuses
    assert "https://schema.org/EventPostponed" not in statuses  # hidden
    parent = graph["Basteln für Kinder #1"]
    assert [s["name"] for s in parent["subEvent"]] == [
        "Programmpunkt 0",
        "Programmpunkt 1",
        "Programmpunkt 2",
    ]
    assert parent["subEvent"][0]["superEvent"] == {"@id": parent["@id"]}
    english = ld_graph(site, "en/2026-11-14")
    assert english[0]["inLanguage"] == "en" and english[0]["name"].endswith("(EN)")


# --- acceptance #19: generated files -------------------------------------------------------


def test_llms_txt(site: Path) -> None:
    text = (site / "llms.txt").read_text(encoding="utf-8")
    assert text.startswith("# Let's Gau")
    assert "Events in Schongau, Altenstadt, Peiting and Hohenfurch" in text
    assert "https://letsgau.de/<lang>/<YYYY-MM-DD>/" in text
    assert "https://letsgau.de/data/events.json" in text and "events.ics" in text
    assert "- `concert`: Konzert / Concert" in text
    assert "collected automatically by AI" in text
    assert "Last updated: 2026-11-13T20:00:00+00:00" in text


def test_public_events_json(site: Path) -> None:
    data = json.loads((site / "data" / "events.json").read_text(encoding="utf-8"))
    assert len(data["events"]) == 102  # without the postponed one
    EventsFile.model_validate(data)


def test_ics_feed(site: Path) -> None:
    raw = (site / "data" / "events.ics").read_bytes()
    text = raw.decode("utf-8")
    assert text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n")
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    assert text.count("BEGIN:VEVENT") == 102
    assert "STATUS:CANCELLED" in text and "STATUS:TENTATIVE" not in text
    assert "DTSTART:20261114T083000Z" in text  # 09:30 in Berlin
    assert "DTSTART;VALUE=DATE:20261112\r\nDTEND;VALUE=DATE:20261120" in text  # multi-day
    assert (site / "data" / "events.en.ics").exists()
    unfolded = text.replace("\r\n ", "")
    assert "SUMMARY:Eishockey: EC Peiting – EV Füssen" in unfolded


def test_sitemap_and_robots(site: Path) -> None:
    sitemap = (site / "sitemap.xml").read_text(encoding="utf-8")
    # (start page + 7 days from tomorrow + about, missing event, privacy) x 2 languages;
    # imprint and feedback are noindex
    assert sitemap.count("<url>") == 22
    assert "<loc>https://letsgau.de/de/</loc>" in sitemap
    assert 'hreflang="en" href="https://letsgau.de/en/"' in sitemap
    assert "/de/2026-11-13/" not in sitemap  # today: the start page shows it
    assert "<loc>https://letsgau.de/de/2026-11-20/</loc>" in sitemap
    assert "/de/2026-11-21/" not in sitemap
    assert "<loc>https://letsgau.de/de/datenschutz/</loc>" in sitemap
    assert 'hreflang="en" href="https://letsgau.de/en/privacy/"' in sitemap
    assert "impressum" not in sitemap and "imprint" not in sitemap and "feedback" not in sitemap
    assert (
        '<xhtml:link rel="alternate" hreflang="en" href="https://letsgau.de/en/2026-11-14/"/>'
        in sitemap
    )
    robots = (site / "robots.txt").read_text(encoding="utf-8")
    for bot in ("GPTBot", "ClaudeBot", "PerplexityBot", "Google-Extended"):
        assert f"User-agent: {bot}\nAllow: /" in robots
    assert "Sitemap: https://letsgau.de/sitemap.xml" in robots
    assert 'name="robots"' not in (site / "de" / "2026-11-14" / "index.html").read_text()
    # with indexing on, only the imprint and the feedback page carry noindex
    noindex = '<meta name="robots" content="noindex">'
    for page in ("de/impressum", "en/imprint", "de/feedback", "en/feedback"):
        assert noindex in (site / page / "index.html").read_text(encoding="utf-8"), page
    for page in ("de/about", "de/fehlt-mein-event", "de/datenschutz", "de"):
        assert noindex not in (site / page / "index.html").read_text(encoding="utf-8"), page


def test_indexing_false_hides_the_site(tmp_path: Path) -> None:
    built = build.build(
        public_config(indexing=False), data_dir=tmp_path / "none", site_dir=tmp_path, now=NOW
    )
    noindex = '<meta name="robots" content="noindex">'
    pages = ("index.html", "de/index.html", "de/2026-11-14/index.html", "en/imprint/index.html")
    for page in pages:
        assert noindex in (tmp_path / page).read_text(encoding="utf-8"), page
    robots = (tmp_path / "robots.txt").read_text(encoding="utf-8")
    assert "Allow: /" in robots  # crawlers must still see the noindex tag
    assert "Sitemap" not in robots and "GPTBot" not in robots
    assert any("noindex" in warning for warning in built.warnings)


# --- acceptance #20: plain HTML contains every event ---------------------------------------


def test_plain_html_contains_every_event(site: Path) -> None:
    page = html.unescape((site / "de" / "2026-11-14" / "index.html").read_text(encoding="utf-8"))
    text = re.sub(r"<script.*?</script>", "", page, flags=re.S)  # what a non-JS client reads
    events = EventsFile.model_validate_json(FIXTURE.read_text(encoding="utf-8")).events
    for event in events:
        assert event.title.de in text
        assert event.description.de in text


def test_page_metadata_for_sharing(site: Path) -> None:
    page = (site / "de" / "2026-11-14" / "index.html").read_text(encoding="utf-8")
    assert (
        '<meta name="description" content="102 Events. '
        "Konzerte, Märkte, Sport und Kultur in Schongau" in page
    )
    assert '<meta property="og:title"' in page and '<meta property="og:url"' in page
    assert 'hreflang="x-default"' in page


GOATCOUNTER = (
    '<script id="goatcounter" data-goatcounter="https://letsgau.goatcounter.com/count" async '
    'src="https://gc.zgo.at/count.js"></script>'
)


def test_goatcounter_counts_every_page_and_is_named_in_the_privacy_page(site: Path) -> None:
    for page in ("de/index.html", "de/2026-11-14/index.html", "en/privacy/index.html"):
        html = (site / page).read_text(encoding="utf-8")
        assert GOATCOUNTER in html, page
        assert 'path:"visit"' in html and "event:true" in html and "sessionStorage" in html, page
    privacy = (site / "de" / "datenschutz" / "index.html").read_text(encoding="utf-8")
    assert "Besucherzählung mit GoatCounter" in privacy and "kein Tracking" not in privacy
    assert "sessionStorage" in privacy
    english = (site / "en" / "privacy" / "index.html").read_text(encoding="utf-8")
    assert "Visitor count with GoatCounter" in english and "no tracking" not in english


def test_without_goatcounter_nothing_is_counted(tmp_path: Path) -> None:
    config = public_config(goatcounter="")
    build.build(config, data_dir=tmp_path / "none", site_dir=tmp_path, now=NOW)
    assert "goatcounter" not in (tmp_path / "de" / "index.html").read_text(encoding="utf-8")
    privacy = (tmp_path / "en" / "privacy" / "index.html").read_text(encoding="utf-8")
    assert "no tracking" in privacy and "GoatCounter" not in privacy


def test_share_image_icons_and_manifest(site: Path) -> None:
    page = (site / "de" / "2026-11-14" / "index.html").read_text(encoding="utf-8")
    assert '<meta property="og:image" content="https://letsgau.de/share.png">' in page
    assert '<meta name="twitter:card" content="summary_large_image">' in page
    assert '<link rel="apple-touch-icon" href="../../assets/apple-touch-icon.png">' in page
    assert '<link rel="manifest" href="../../site.webmanifest">' in page
    root = (site / "index.html").read_text(encoding="utf-8")
    assert 'property="og:image" content="https://letsgau.de/share.png"' in root
    assert (site / "share.png").read_bytes()[:4] == b"\x89PNG"
    for icon in ("apple-touch-icon.png", "icon-192.png", "icon-512.png"):
        assert (site / "assets" / icon).is_file(), icon
    manifest = json.loads((site / "site.webmanifest").read_text(encoding="utf-8"))
    assert manifest["short_name"] == "Let's Gau" and manifest["start_url"] == "de/"
    assert {i["sizes"] for i in manifest["icons"]} >= {"192x192", "512x512"}


def test_share_image_is_optional(tmp_path: Path) -> None:
    config = public_config()
    config = config.model_copy(update={"site": config.site.model_copy(update={"share_image": ""})})
    build.build(config, data_dir=tmp_path / "none", site_dir=tmp_path / "site", now=NOW)
    page = (tmp_path / "site" / "de" / "index.html").read_text(encoding="utf-8")
    assert "og:image" not in page and not (tmp_path / "site" / "share.png").exists()
