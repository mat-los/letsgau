# ADR-007: Run log and diagnostics report on the data branch

- Status: accepted
- Date: 2026-12-05

## Context

What a run did was only visible in the GitHub job summary of that run: it is
spread over many runs, disappears with the run history and is not visible to
visitors. The operator wanted to see, without digging through logs, what the
latest runs changed and whether something needs attention (failed runs,
unreachable sources, candidates the AI dropped, wrong merges, an expired
Instagram token). The concept's backlog had a crawler report as a GitHub issue.

## Decision

- The scheduler adds one entry per events and discovery run (and per failed
  geo, discovery or events run) to `data/runs.json`, keeping the latest 10
  runs per job (`src/letsgau/runlog.py`). Lists are capped at 60 entries.
- From it, the scheduler rewrites `data/report.md` on the `data` branch: the
  operator's report with "needs attention", run health, dropped candidates,
  merges, source health and what waits for review. It is a file, not an issue:
  no extra workflow permission, no notification noise, and it lives next to
  the data it describes (ADR-004).
- The site gets a public "recent changes" page (`/de/neu/`, `/en/new/`, linked
  from the footer, `noindex`) with only the new, cancelled and moved events per
  run. Internals (sources, costs, dropped candidates) stay in the report.
- Writing the log or the report never fails a run.

## Consequences

- One more data file (`runs.json`, schema in DATA_MODEL.md); deleting it only
  empties the page and the report until the next runs.
- If the repository is public, the report is public too (on the `data`
  branch). It therefore holds counts, titles, reasons and URLs only, never AI
  transcripts or secrets.
- The page fills itself from the events' `first_seen` dates until 10 runs are
  logged.
