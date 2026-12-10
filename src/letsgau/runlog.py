"""Run log and diagnostics report: what the latest runs did.

* ``data/runs.json`` keeps the latest :data:`RUNS_KEPT` runs per job (events, discovery, and
  geo runs that failed), written by the scheduler after every stage that is not a dry run.
  Each entry holds counts, the events that were added, cancelled or postponed, and for the
  operator the candidates that were dropped, the merges, warnings and the AI's notes.
* The site's "recent changes" page (:mod:`letsgau.build`) shows the public part: new,
  cancelled and moved events per events run.
* ``data/report.md`` is the operator's diagnostics report on the ``data`` branch: run
  health, things that need attention, source health, dropped candidates and what waits for
  review. It is rewritten whenever the run log changes. It holds counts, reasons and URLs,
  never AI transcripts, costs beyond the estimate the job summary shows, or secrets.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from letsgau.models import (
    Event,
    InstagramFile,
    RunDropped,
    RunEvent,
    RunLogEntry,
    RunsFile,
    SourcesFile,
    SourceStatus,
    State,
    Usage,
)
from letsgau.util import DATA_DIR, load_json, logger, write_json

RUNS_KEPT = 10
"""Runs kept per job in ``data/runs.json``."""
LIST_LIMIT = 60
"""Most entries kept per list of one run (added, rejected, ...), so the file stays small."""
LOGGED_JOBS = ("events", "discovery")
"""Jobs logged on every run; ``geo`` is logged only when it fails (it runs daily)."""
COST_JUMP = 2.0
"""A run is flagged when its estimated cost is this many times the median of earlier runs."""
QUIET_RUNS = 3
"""An active source that found nothing in this many runs in a row is listed for a look."""


# --- the run log ---------------------------------------------------------------------------


def load_runs(data_dir: Path = DATA_DIR) -> RunsFile:
    """``data/runs.json``; an empty log if it is missing or unreadable (never fails a run)."""
    try:
        runs = load_json(data_dir / "runs.json", RunsFile)
    except ValueError as exc:
        _log(f"ignoring invalid run log: {exc}")
        runs = None
    return runs or RunsFile(updated_at=datetime.now(UTC).replace(microsecond=0))


def _event(event: Event) -> RunEvent:
    return RunEvent(id=event.id, title=event.title, date=event.schedule.start_date)


def _events(ids: Iterable[str], known: dict[str, Event]) -> list[RunEvent]:
    return [_event(known[i]) for i in ids if i in known][:LIST_LIMIT]


def _title(key: str, known: dict[str, Event]) -> str:
    return known[key].title.de if key in known else key


def entry_for(
    job: str,
    started: datetime,
    *,
    ok: bool,
    result: Any = None,
    error: str = "",
    seconds: float = 0.0,
) -> RunLogEntry:
    """The run log entry of one stage (``result`` is the stage's result object, if any)."""
    usage = getattr(result, "usage", None)
    entry = RunLogEntry(
        job=job,  # type: ignore[arg-type]
        started=started,
        ok=ok,
        error=error[:500],
        seconds=seconds,
        usage=usage if isinstance(usage, Usage) else Usage(),
    )
    if not ok or result is None:
        return entry
    if job == "events":
        _fill_events(entry, result)
    elif job == "discovery":
        entry.sources_added = list(getattr(result, "added", []))[:LIST_LIMIT]
        entry.instagram_added = list(getattr(result, "instagram_added", []))[:LIST_LIMIT]
        entry.warnings = list(getattr(result, "warnings", []))[:LIST_LIMIT]
        entry.notes = list(getattr(result, "notes", []))[:LIST_LIMIT]
    return entry


def _fill_events(entry: RunLogEntry, result: Any) -> None:
    before: list[Event] = getattr(result, "before", [])
    stored: list[Event] = getattr(result, "stored", [])
    crawled: list[Event] = getattr(result, "events", [])
    # later sources win: the stored state after the merge names an event best
    known = {e.id: e for e in [*before, *crawled, *stored]}
    entry.events_total = len(stored)
    report = getattr(result, "merge", None)
    if report is not None:
        entry.added = _events(report.added, known)
        entry.cancelled = _events(report.cancelled, known)
        entry.postponed = _events(report.postponed, known)
        entry.updated = len(report.updated)
        entry.deleted = len(report.deleted)
        entry.merged = [
            f"{_title(new, known)} -> {_title(old, known)}" for new, old in report.merged_fuzzy
        ][:LIST_LIMIT]
        entry.excluded = [
            RunDropped(title=_title(key, known), reason=reason)
            for key, reason in report.excluded.items()
        ][:LIST_LIMIT]
    rejected = [r for batch in getattr(result, "batches", []) for r in batch.rejected]
    entry.rejected = [RunDropped(title=r.title, reason=r.reason) for r in rejected][:LIST_LIMIT]
    entry.notes = [
        f"batch {b.number}: {b.notes}" for b in getattr(result, "batches", []) if b.notes
    ][:LIST_LIMIT]
    entry.warnings = list(getattr(result, "warnings", []))[:LIST_LIMIT]
    swept: dict[str, str] = getattr(result, "swept", {})
    entry.sources_read = len(swept)
    entry.sources_with_events = sum(v == "events" for v in swept.values())
    entry.sources_unreachable = sorted(u for u, v in swept.items() if v == "unreachable")[
        :LIST_LIMIT
    ]


def record(entry: RunLogEntry, data_dir: Path = DATA_DIR) -> RunsFile:
    """Add ``entry`` to ``data/runs.json`` (newest first, :data:`RUNS_KEPT` per job)."""
    runs = load_runs(data_dir)
    kept: list[RunLogEntry] = []
    count: dict[str, int] = {}
    for run in sorted([entry, *runs.runs], key=lambda r: r.started, reverse=True):
        count[run.job] = count.get(run.job, 0) + 1
        if count[run.job] <= RUNS_KEPT:
            kept.append(run)
    runs = RunsFile(updated_at=datetime.now(UTC).replace(microsecond=0), runs=kept)
    write_json(data_dir / "runs.json", runs)
    return runs


# --- the diagnostics report ------------------------------------------------------------


def _stamp(at: datetime, tz: ZoneInfo) -> str:
    return at.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _cell(text: str) -> str:
    return text.replace("|", "/").replace("\n", " ").strip()


def _bullets(items: Sequence[str], empty: str = "none") -> list[str]:
    return [f"- {_cell(i)}" for i in items] if items else [f"- {empty}"]


def _load(path: Path, model: Any) -> Any:
    try:
        return load_json(path, model)
    except ValueError:
        return None


def _pending_suggestions(data_dir: Path) -> int:
    path = data_dir / "suggested.md"
    if not path.exists():
        return 0
    return len(re.findall(r"^- url: ", path.read_text(encoding="utf-8"), flags=re.M))


def _pending_candidates(candidates_file: Path, instagram: InstagramFile | None) -> int:
    if not candidates_file.exists():
        return 0
    try:
        listed = yaml.safe_load(candidates_file.read_text(encoding="utf-8")) or []
    except yaml.YAMLError:
        return 0
    known = set(instagram.accounts) | set(instagram.rejected) if instagram else set()
    names = {str(c.get("username", "")).lower() for c in listed if isinstance(c, dict)}
    return len(names - {k.lower() for k in known} - {""})


def attention(
    runs: RunsFile,
    state: State | None,
    sources: SourcesFile | None,
    instagram: InstagramFile | None,
) -> list[str]:
    """Things the operator should look at, most important first."""
    items: list[str] = []
    for job, when in sorted((state.last_failed if state else {}).items()):
        items.append(f"The latest {job} run failed ({when:%Y-%m-%d}).")
    latest = {}
    for run in runs.runs:
        latest.setdefault(run.job, run)
    events = latest.get("events")
    if events and events.ok:
        items += [f"Warning in the latest events run: {w}" for w in events.warnings]
        if events.sources_unreachable:
            items.append(
                f"{len(events.sources_unreachable)} source(s) unreachable in the latest "
                "events run (see Sources)."
            )
    for job in LOGGED_JOBS:
        ok = [r for r in runs.runs if r.job == job and r.ok]
        if len(ok) >= 3 and ok[0].usage.cost_usd:
            earlier = median(r.usage.cost_usd for r in ok[1:])
            if earlier and ok[0].usage.cost_usd > COST_JUMP * earlier:
                items.append(
                    f"The latest {job} run cost ${ok[0].usage.cost_usd:.2f}, more than "
                    f"{COST_JUMP:g}x the usual ${earlier:.2f} (estimate at API prices)."
                )
    if instagram:
        broken = {
            name: account
            for name, account in instagram.accounts.items()
            if account.status in ("error", "not_found", "not_business") or account.last_error
        }
        if any("auth" in a.last_error for a in broken.values()):
            items.append(
                "Instagram: the access token was refused (expired or revoked); renew "
                "INSTAGRAM_ACCESS_TOKEN."
            )
        if broken:
            items.append(f"Instagram: {len(broken)} account(s) cannot be read (see Sources).")
    if sources:
        dormant = sum(s.status is SourceStatus.DORMANT for s in sources.sources)
        if dormant:
            items.append(f"{dormant} source(s) are dormant (found nothing for a while).")
    return items


def report_markdown(
    runs: RunsFile,
    *,
    state: State | None = None,
    sources: SourcesFile | None = None,
    instagram: InstagramFile | None = None,
    suggestions: int = 0,
    candidates: int = 0,
    now: datetime | None = None,
    timezone: str = "UTC",
) -> str:
    """The text of ``data/report.md``."""
    tz = ZoneInfo(timezone)
    now = now or datetime.now(UTC)
    lines = [
        "# Let's Gau run report",
        "",
        f"Generated {_stamp(now, tz)} ({timezone}) from `runs.json`, `state.json`, "
        "`sources.json` and `instagram.json`. Rewritten after every events or discovery run.",
        "",
        "## Needs attention",
        "",
        *_bullets(attention(runs, state, sources, instagram), "nothing"),
        "",
        "## Latest runs",
        "",
        "| Started | Job | Result | Time | AI calls | Searches | Cost (est.) | Changes |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for run in runs.runs:
        if not run.ok:
            result, changes = "failed", _cell(run.error)
        elif run.job == "events":
            result = "ok"
            changes = (
                f"{len(run.added)} new, {run.updated} updated, {len(run.cancelled)} cancelled, "
                f"{len(run.postponed)} moved, {run.deleted} past deleted, "
                f"{len(run.rejected)} rejected, {len(run.excluded)} excluded; "
                f"{run.sources_with_events}/{run.sources_read} sources with events"
            )
        elif run.job == "discovery":
            result = "ok"
            changes = (
                f"{len(run.sources_added)} new sources, "
                f"{len(run.instagram_added)} new Instagram accounts"
            )
        else:
            result, changes = "ok", ""
        u = run.usage
        lines.append(
            f"| {_stamp(run.started, tz)} | {run.job} | {result} | {run.seconds:.0f} s | "
            f"{u.requests} | {u.web_searches} | ${u.cost_usd:.2f} | {changes} |"
        )
    if not runs.runs:
        lines.append("| - | - | no runs logged yet | | | | | |")

    events = next((r for r in runs.runs if r.job == "events" and r.ok), None)
    lines += ["", "## Latest events run in detail", ""]
    if events is None:
        lines.append("No successful events run logged yet.")
    else:
        lines += [
            f"Started {_stamp(events.started, tz)}; {events.events_total} events stored.",
            "",
            "### Dropped by the validation",
            "",
            *_bullets([f"{r.title}: {r.reason}" for r in events.rejected]),
            "",
            "### Removed or dropped by topic, title pattern or as offers",
            "",
            *_bullets([f"{r.title}: {r.reason}" for r in events.excluded]),
            "",
            "### Merged as duplicates (check for wrong merges)",
            "",
            *_bullets(events.merged),
            "",
            "### Warnings",
            "",
            *_bullets(events.warnings),
            "",
            "### Notes of the AI",
            "",
            *_bullets(events.notes),
        ]

    lines += ["", "## Sources", ""]
    if sources is None:
        lines.append("`sources.json` is missing.")
    else:
        by_status = {s.value: 0 for s in SourceStatus}
        for source in sources.sources:
            by_status[source.status.value] += 1
        lines.append(", ".join(f"{n} {status}" for status, n in by_status.items()) + ".")
        unreachable = [s.url for s in sources.sources if s.last_result == "unreachable"] + (
            events.sources_unreachable if events else []
        )
        quiet = [
            f"{s.url} ({s.empty_runs} runs without events)"
            for s in sources.sources
            if s.status is SourceStatus.ACTIVE and s.empty_runs >= QUIET_RUNS
        ]
        dormant = [s.url for s in sources.sources if s.status is SourceStatus.DORMANT]
        lines += [
            "",
            "### Unreachable in the latest run",
            "",
            *_bullets(sorted(set(unreachable))),
            "",
            f"### Active, but nothing found in {QUIET_RUNS}+ runs in a row",
            "",
            *_bullets(sorted(quiet)),
            "",
            "### Dormant (read again only after a pause)",
            "",
            *_bullets(sorted(dormant)),
        ]
    if instagram is not None:
        active = sum(a.status == "active" for a in instagram.accounts.values())
        broken = [
            f"{name}: {a.status}" + (f" ({a.last_error})" if a.last_error else "")
            for name, a in sorted(instagram.accounts.items())
            if a.status in ("error", "not_found", "not_business") or a.last_error
        ]
        lines += [
            "",
            "### Instagram",
            "",
            f"{active} of {len(instagram.accounts)} accounts active, "
            f"{len(instagram.posts)} posts read.",
            "",
            *_bullets(broken, "no account with errors"),
        ]

    lines += [
        "",
        "## Waiting for review",
        "",
        f"- Whitelist suggestions in `suggested.md`: {suggestions}",
        f"- Instagram candidates not checked yet (`instagram_candidates.yaml`): {candidates}",
    ]
    discovery = next((r for r in runs.runs if r.job == "discovery" and r.ok), None)
    if discovery is not None:
        lines += [
            "",
            f"Latest discovery run ({_stamp(discovery.started, tz)}):",
            "",
            *_bullets(
                [f"new source: {u}" for u in discovery.sources_added]
                + [f"new Instagram account: {n}" for n in discovery.instagram_added],
                "nothing new",
            ),
        ]
        if discovery.notes:
            lines += ["", "Notes of the AI:", "", *_bullets(discovery.notes)]
    return "\n".join(lines) + "\n"


def write_report(
    data_dir: Path = DATA_DIR,
    *,
    timezone: str = "UTC",
    candidates_file: Path | None = None,
    now: datetime | None = None,
) -> Path:
    """Write ``data/report.md`` from the data files in ``data_dir``."""
    instagram = _load(data_dir / "instagram.json", InstagramFile)
    text = report_markdown(
        load_runs(data_dir),
        state=_load(data_dir / "state.json", State),
        sources=_load(data_dir / "sources.json", SourcesFile),
        instagram=instagram,
        suggestions=_pending_suggestions(data_dir),
        candidates=_pending_candidates(candidates_file, instagram) if candidates_file else 0,
        now=now,
        timezone=timezone,
    )
    path = data_dir / "report.md"
    path.write_text(text, encoding="utf-8")
    return path


# --- the public page -----------------------------------------------------------------------


def recent_changes(
    runs: RunsFile, events: Sequence[Event], tz: ZoneInfo, *, limit: int = RUNS_KEPT
) -> list[tuple[date, RunLogEntry | None, list[RunEvent]]]:
    """The groups of the "recent changes" page, newest first: (day, logged events run or
    ``None``, added events). Logged runs come first; while fewer than ``limit`` are logged,
    older days are filled in from the ``first_seen`` dates of the stored events (added
    events only)."""
    groups: list[tuple[date, RunLogEntry | None, list[RunEvent]]] = []
    logged = [r for r in runs.runs if r.job == "events" and r.ok][:limit]
    for run in logged:
        groups.append((run.started.astimezone(tz).date(), run, list(run.added)))
    oldest = min((g[0] for g in groups), default=None)
    by_day: dict[date, list[RunEvent]] = {}
    for event in events:
        if event.parent_id is None and (oldest is None or event.first_seen < oldest):
            by_day.setdefault(event.first_seen, []).append(_event(event))
    for day in sorted(by_day, reverse=True)[: max(0, limit - len(groups))]:
        groups.append((day, None, sorted(by_day[day], key=lambda e: (e.date, e.title.de))))
    return groups


_log = logger("runlog")
