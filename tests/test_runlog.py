"""Tests for the run log (``data/runs.json``) and the diagnostics report (``report.md``)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from letsgau import runlog, scheduler
from letsgau.config import load_config
from letsgau.crawl import BatchReport, Rejected
from letsgau.merge import MergeReport
from letsgau.models import (
    EventsFile,
    InstagramAccount,
    InstagramFile,
    RunLogEntry,
    RunsFile,
    Source,
    SourceOrigin,
    SourcesFile,
    SourceStatus,
    State,
    Usage,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG = load_config(REPO_ROOT / "instance" / "config.yaml")
EVENTS = EventsFile.model_validate_json(
    (REPO_ROOT / "tests" / "fixtures" / "site" / "events.json").read_text(encoding="utf-8")
).events
BERLIN = ZoneInfo("Europe/Berlin")
START = datetime(2026, 11, 12, 1, 0, tzinfo=UTC)


def crawl_result() -> SimpleNamespace:
    a, b, c, d = EVENTS[:4]
    merge = MergeReport(
        added=[a.id],
        updated=[b.id],
        cancelled=[c.id],
        merged_fuzzy=[(a.id, b.id)],
        excluded={d.id: "not an event (offer)"},
        deleted=["gone-1", "gone-2"],
    )
    batch = BatchReport(
        number=1,
        places=["Schongau"],
        rejected=[Rejected("Konzert in Zürich", "place not in the region")],
        notes="https://example.org/termine moved to /events",
    )
    return SimpleNamespace(
        events=[a, b],
        before=[b, c, d],
        stored=[a, b, c],
        merge=merge,
        batches=[batch],
        warnings=["batch 2: timeout"],
        swept={"https://a.example/": "events", "https://b.example/": "unreachable"},
        usage=Usage(requests=4, web_searches=3, cost_usd=1.5),
    )


def test_events_entry_names_changes_and_drops() -> None:
    entry = runlog.entry_for("events", START, ok=True, result=crawl_result(), seconds=12.3)
    a, b, c, d = EVENTS[:4]
    assert [e.id for e in entry.added] == [a.id] and entry.added[0].title == a.title
    assert [e.id for e in entry.cancelled] == [c.id]
    assert entry.updated == 1 and entry.deleted == 2 and entry.events_total == 3
    assert entry.merged == [f"{a.title.de} -> {b.title.de}"]
    assert entry.excluded[0].title == d.title.de and "offer" in entry.excluded[0].reason
    assert entry.rejected[0].reason == "place not in the region"
    assert entry.notes == ["batch 1: https://example.org/termine moved to /events"]
    assert entry.sources_read == 2 and entry.sources_with_events == 1
    assert entry.sources_unreachable == ["https://b.example/"]
    assert entry.usage.requests == 4 and entry.seconds == 12.3


def test_discovery_entry_keeps_the_notes_of_the_ai() -> None:
    result = SimpleNamespace(
        added=["https://new.example/"],
        instagram_added=[],
        warnings=[],
        notes=["batch 2 (venues): regioactive.de returned 403"],
        usage=Usage(requests=3),
    )
    entry = runlog.entry_for("discovery", START, ok=True, result=result)
    assert entry.notes == ["batch 2 (venues): regioactive.de returned 403"]
    text = runlog.report_markdown(
        RunsFile(updated_at=START, runs=[entry]),
        state=State(),
        sources=None,
        instagram=None,
        now=START,
    )
    assert "Notes of the AI:" in text
    assert "- batch 2 (venues): regioactive.de returned 403" in text


def test_failed_entry_keeps_only_the_error() -> None:
    entry = runlog.entry_for("events", START, ok=False, error="every batch failed")
    assert not entry.ok and entry.error == "every batch failed" and entry.added == []


def test_record_keeps_the_latest_runs_per_job(tmp_path: Path) -> None:
    for i in range(runlog.RUNS_KEPT + 3):
        runlog.record(runlog.entry_for("events", START + timedelta(days=i), ok=True), tmp_path)
    runlog.record(runlog.entry_for("discovery", START, ok=True), tmp_path)
    runs = runlog.load_runs(tmp_path).runs
    assert sum(r.job == "events" for r in runs) == runlog.RUNS_KEPT
    assert runs[0].started == START + timedelta(days=runlog.RUNS_KEPT + 2)  # newest first
    assert any(r.job == "discovery" for r in runs)


def test_invalid_run_log_is_replaced(tmp_path: Path) -> None:
    (tmp_path / "runs.json").write_text("{broken", encoding="utf-8")
    runlog.record(runlog.entry_for("events", START, ok=True), tmp_path)
    assert len(runlog.load_runs(tmp_path).runs) == 1


def test_report_lists_problems_and_details() -> None:
    runs = RunsFile(
        updated_at=START,
        runs=[
            runlog.entry_for("events", START, ok=True, result=crawl_result()),
            *[
                RunLogEntry(
                    job="events",
                    started=START - timedelta(days=i),
                    ok=True,
                    usage=Usage(cost_usd=0.5),
                )
                for i in range(1, 4)
            ],
            RunLogEntry(job="discovery", started=START, ok=False, error="no answer"),
        ],
    )
    source = Source(
        url="https://quiet.example/",
        domain="quiet.example",
        origin=SourceOrigin.WHITELIST,
        first_seen=date(2026, 11, 1),
        empty_runs=4,
    )
    dormant = source.model_copy(
        update={"url": "https://sleep.example/", "status": SourceStatus.DORMANT}
    )
    instagram = InstagramFile(
        updated_at=START,
        accounts={
            "club": InstagramAccount(
                origin="whitelist", status="error", first_seen=date(2026, 11, 1), last_error="auth"
            )
        },
    )
    text = runlog.report_markdown(
        runs,
        state=State(last_failed={"discovery": START}),
        sources=SourcesFile(updated_at=START, sources=[source, dormant]),
        instagram=instagram,
        suggestions=2,
        candidates=5,
        now=START,
        timezone="Europe/Berlin",
    )
    assert "The latest discovery run failed (2026-11-12)." in text
    assert "Warning in the latest events run: batch 2: timeout" in text
    assert "cost $1.50, more than 2x the usual $0.50" in text
    assert "renew INSTAGRAM_ACCESS_TOKEN" in text
    assert "- Konzert in Zürich: place not in the region" in text
    assert "- https://quiet.example/ (4 runs without events)" in text
    assert "- https://sleep.example/" in text and "- https://b.example/" in text
    assert "- club: error (auth)" in text
    assert "Whitelist suggestions in `suggested.md`: 2" in text
    assert "| 2026-11-12 02:00 | discovery | failed |" in text
    assert "token=" not in text


def test_recent_changes_fills_older_days_from_first_seen() -> None:
    newest = max(e.first_seen for e in EVENTS)
    logged = RunLogEntry(
        job="events",
        started=datetime(newest.year, newest.month, newest.day, 1, tzinfo=UTC),
        ok=True,
        added=[runlog._event(EVENTS[0])],
    )
    runs = RunsFile(updated_at=START, runs=[logged])
    groups = runlog.recent_changes(runs, EVENTS, BERLIN, limit=3)
    assert groups[0][1] is logged and groups[0][2] == logged.added
    assert all(run is None for _, run, _ in groups[1:])
    assert all(day < newest for day, _, _ in groups[1:])
    assert len(groups) <= 3


def test_scheduler_logs_runs_and_writes_the_report(tmp_path: Path) -> None:
    data = tmp_path / "data"

    def broken(config: object, dry_run: bool = False) -> None:
        raise RuntimeError("search failed")

    def fine(config: object, dry_run: bool = False) -> None:
        return None

    runners = {name: fine for name in scheduler.STAGES} | {"discovery": broken}
    scheduler.execute(CONFIG, "all", runners, data_dir=data, now=START)
    runs = runlog.load_runs(data).runs
    assert {(r.job, r.ok) for r in runs} == {("events", True), ("discovery", False)}
    assert next(r for r in runs if r.job == "discovery").error == "search failed"
    report = (data / "report.md").read_text(encoding="utf-8")
    assert "The latest discovery run failed" in report

    # a dry run logs nothing
    scheduler.execute(CONFIG, "events", runners, data_dir=data, now=START, dry_run=True)
    assert len(runlog.load_runs(data).runs) == 2
