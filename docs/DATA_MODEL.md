# Data model

The files in `data/` (on the `data` branch, written only by the bot) hold the
entire state. Each event is stored exactly once, even if it spans several days
or appears on several pages. Past events are deleted during merge; Git history
is the record.

| File | Content |
| --- | --- |
| `data/places.json` | places of the configured municipalities with coordinates, plus a fingerprint of the municipality list |
| `data/sources.json` | known sources with origin, status and hit statistics |
| `data/events.json` | all events from yesterday to `store_days` ahead (searched up to `crawl_days`) |
| `data/pages.json` | source pages already read as text, by URL, with the events found on them |
| `data/flyers.json` | flyer files already read by the AI, by SHA-256 of the file, with the events found on them |
| `data/instagram.json` | Instagram accounts, posts already read, rejected candidates, venues seen by discovery |
| `data/state.json` | last run per job, geo fingerprint, usage of the last run |
| `data/runs.json` | the latest runs per job: what each changed and left out |
| `data/suggested.md` | whitelist and blacklist candidates from discovery (ADR-004) |
| `data/report.md` | the operator's diagnostics report, generated from the files above |

Pydantic models live in `src/letsgau/models.py`. Data models reject unknown
keys, so schema drift is caught when a file is loaded.

## Flyer cache (`data/flyers.json`)

Written by the events stage for pages on the flyer list. `files` maps the
SHA-256 of each downloaded image/PDF to `page_url`, `file_url`, `kind`
(`image`/`pdf`), `version` (extraction version; older entries are read again),
`first_seen`, `last_seen` and `events`: the raw event candidates the AI read
from that file, all of them up to `store_days`. On later runs an unchanged file
is not sent to the AI again; its cached candidates are validated against the
current date and merged like freshly read ones. Entries whose file has not been
on its page for 30 days are dropped. Deleting the file only means every flyer
is read again once.

## Page cache (`data/pages.json`)

Written by the events stage (sweep mode) for every whitelist and known source.
`pages` maps the source URL to `mode` (`text`: read from its downloaded text;
`agent`: not readable as text, read by the agent sweep, with the `reason`),
`sha256` of the text (all pages of the list, up to 5, about 40,000 characters),
`version`, `first_seen`, `last_seen`, `last_changed`, `events`: the raw
event candidates the AI read from the text, all of them up to `store_days`,
and `seen`: the known events it found there again (`known_seen`: id plus what
changed). An
unchanged text is not sent to the AI again; its cached candidates are validated
against the current date and merged like freshly read ones. An `agent` page is
not downloaded again for 28 days. Entries not used for 30 days are dropped;
deleting the file only means every page is read again once.

## Instagram (`data/instagram.json`)

Written by the events stage when `sources.instagram_file` is set; discovery
adds the accounts it finds.

- `accounts`: account name → `origin` (`whitelist` from the list, `mined` from
  links on pages the crawl read, or found by discovery), `places`, `status` (`new`, `active`,
  `not_business`, `not_found`, `error`), `first_seen`, `last_checked`,
  `last_error`. Accounts that cannot be read are tried again after 30 days.
- `posts`: media ID → `username`, `permalink`, `posted`, `version`,
  `first_seen`, `last_seen` and `events` (raw candidates, validated again on
  every use). A post is read by the AI once; posts older than
  `max_post_age_days` + 30 days are dropped.
- `rejected`: candidate account names from discovery that failed the profile
  check → `checked`, `reason` (`profile does not name the place`,
  `not_business`, `not_found`, …), `name` (the organiser). Checked again after
  180 days.
- `venues`: cafés, bars, clubs and venues the discovery passes saw (by name)
  → `places`, `website`, `first_seen`, `last_seen`; input for the scheduled
  Instagram lookup session.

Deleting the file only means the recent posts are read again once and mined
accounts are found again.

## Places (`data/places.json`)

Written by the geo stage. Besides the place list it stores the inputs it was
computed from, so the next run can tell whether anything changed.

```json
{
  "schema_version": 1,
  "fingerprint": "sha256:3f1c0a9b2d4e5f60",
  "generated_at": "2026-11-13T04:00:00Z",
  "municipalities": ["Schongau 86956", "Altenstadt 86972"],
  "places": [
    { "name": "Schongau", "osm_id": "node/240040710", "place_type": "town",
      "lat": 47.8116, "lon": 10.8966, "origin": "municipality", "municipality": "Schongau" }
  ]
}
```

| Field | Rule |
| --- | --- |
| `fingerprint` | `sha256:` + first 16 hex chars of the hash of `municipalities` |
| `municipalities` | the configured municipalities as "name postcode"; a change recomputes the list and forces discovery |
| `places[].osm_id` | OpenStreetMap element, e.g. `node/240040710` |
| `places[].origin` | `municipality`; older files also have `area` or `include` |
| `places[].municipality` | municipality (OSM `admin_level=8`) the place belongs to, e.g. `Altenstadt` for Schwabniederhofen; the place's own name for a district listed in `region.municipalities[].separate` |
| order | per municipality in config order, its main place first, then by name |

Files written before 2026-11 also carry `center`, `drive_time_minutes`,
`place_types`, `include_places`, `exclude_places` and per place
`drive_time_minutes` and `distance_km`. They still load (the fields are optional
and ignored); the next geo run rewrites the file without them.

## State (`data/state.json`)

Written by the scheduler and the stages; the scheduler decides from it which
jobs are due.

| Field | Rule |
| --- | --- |
| `schema_version` | `1` |
| `geo_fingerprint` | fingerprint of the last geo computation |
| `force_discovery` | set to `true` when the geo fingerprint changes; the discovery stage clears it (Phase 7) |
| `last_run` | map job name → UTC timestamp of the last successful run |
| `last_failed` | map job name → UTC timestamp of the last failed run; removed by the job's next successful run, so an entry means its latest run failed. Optional: files without it load unchanged. The site footer shows, next to "Zuletzt aktualisiert" (the build), the latest run of `events`, `discovery` and `geo` with ✓ or ⚠ |
| `last_usage` | map job name → AI usage of the last run: `requests`, `web_searches`, `web_fetches`, `input_tokens`, `output_tokens`, `cost_usd` (cost at API prices; in subscription mode the CLI's `total_cost_usd`, not billed), `duration_s` (Phase 2) |

## Event

```json
{
  "id": "2026-11-28-weihnachtsmarkt-schongau",
  "parent_id": null,
  "title": { "de": "Schongauer Weihnachtsmarkt", "en": "Schongau Christmas Market" },
  "description": { "de": "Buden und Glühwein in der Altstadt.", "en": "Stalls and mulled wine in the old town." },
  "venue": { "name": "Marienplatz", "place": "Schongau", "address": null },
  "schedule": {
    "start_date": "2026-11-28", "end_date": "2026-12-23",
    "start_time": null, "end_time": null, "all_day": true,
    "dates": null,
    "opening_hours": [ { "days": "mon-fri", "from": "16:00", "to": "20:00" } ]
  },
  "primary_tag": "market-festival",
  "tags": ["market-festival", "food-drink"],
  "status": "scheduled",
  "kind": "event",
  "postponed_to": null,
  "sources": [ { "url": "https://...", "primary": true, "first_seen": "2026-11-09", "last_seen": "2026-11-12" } ],
  "first_seen": "2026-11-09", "last_verified": "2026-11-12"
}
```

The example is invented and only shows the shape. The file itself is
`{"schema_version": 1, "updated_at": "<UTC>", "events": [...]}`, sorted by
start date, start time and id.

| Field | Rule |
| --- | --- |
| `id` | stable: start date + slug of the German title and the place (umlauts as `ae`/`oe`/`ue`/`ss`; the place is left out if the title already contains it), e.g. `2026-11-28-weihnachtsmarkt-schongau`; never changes on merge |
| `parent_id` | set for program items (e.g. a band at a medieval market); venue is inherited from the parent. The merge also sets it when it groups separately announced acts of one occasion under a main event it adds; a crawl result without it keeps the stored link |
| `title`, `description` | always DE and EN; proper names unchanged; description ≤ `description_max_chars`, own words |
| `schedule.start_time` | `null` if unknown; never guessed |
| `schedule.end_date`, `schedule.end_time` | the real end. An event that ends by 06:00 counts for the evening before, not for the day it ends on (a party 21:00–04:00 is a single-day event), unless `dates` or `opening_hours` are set |
| `schedule.dates` | list of single days if not continuous (e.g. only Advent weekends) |
| `schedule.opening_hours` | optional, per weekday (`mon-fri`) or per date (`2026-11-21`, a date wins over its weekday); the site shows today's hours, or the start time if `from` equals `to` (screenings) |
| `primary_tag` | exactly one; drives grouping by category |
| `tags` | 1–3 from the fixed list, includes `primary_tag` |
| `status` | `scheduled`, `postponed` or `cancelled`. Files from before the removal of `unconfirmed` load with it read as `scheduled` and without the old `misses` field; the next events run writes them without both (that is the migration) |
| `kind` | `event` (one-off or special occasion), `routine` (regular worship and prayer groups, weekly club or senior groups, training, lower-league and youth matches) or `course` (a single-day course or workshop that can be booked on its own); the site lists all kinds alike. `null` = not classified yet: files from before the field load unchanged; the crawl reports the kind of every known event it finds again (`known_seen`), and the merge model classifies the rest on the next events run (that is the migration). An entry the crawl calls `offer` (menu specials, discounts, opening hours, appointments) or `course_series` (a course over several sessions booked as a whole) is dropped, or removed by the merge if it was stored; the merge model never removes anything |
| `sources` | all occurrences; exactly one is `primary`, preferably the organizer's page |

Status lifecycle: see [ARCHITECTURE.md](ARCHITECTURE.md#event-status-lifecycle).

Merge rules (Phase 3, `src/letsgau/merge.py`):

- **Same event:** equal `id`, or overlapping dates, same municipality (or the
  same venue name on a shared source page, for an event a listing files under
  the wrong municipality), start times at most 2 h apart on a shared day (when
  both are known; a day's start time is `start_time` or that day's
  `opening_hours` entry with `from` = `to`) and similar titles (normalized:
  lower case, umlauts, without filler words, place names and years). Similarity
  ≥ 0.85 merges directly, 0.5–0.85 is decided by the merge model, and so is any
  pair with the same first day, start time and municipality, or the same start
  time on a later shared day (one date of a series) with similarity ≥ 0.4 (also
  two stored events, so old duplicates get cleaned up). A program item never
  matches a main event, with one exception: an event without `parent_id` (the crawl does
  not know the groups the merge made) matches a program item with a clearly equal title
  (≥ 0.85) that is closer to the item than to its main event; the item keeps its link.
- **On a match** the stored `id` and `first_seen` stay, texts, schedule, tags
  and status come from the crawl (a single day of a known multi-day event keeps
  the full range), sources are appended.
- **Not found again:** the event stays as it is. The crawl is an AI search that
  does not find every event on every run, so a missing hit is no evidence that an
  event was dropped; only an explicit cancellation or new date changes the status.
- **Topic check:** new and stored events matching `excluded_topics` (judged by
  the merge model) are dropped or removed and logged; events whose German title
  matches `excluded_title_patterns` are removed without asking the AI, and
  entries the crawl calls `offer` or `course_series` are removed.
- **Weekly meetings:** a `routine` or `course` stored only with its first and last
  date, both on the same weekday, gets one date per week in `schedule.dates`, so it
  is listed on that weekday instead of every day (school and public holidays are
  not known). Entries with `dates` or `opening_hours`, and every `event`, stay.
- **Occasions:** acts announced one by one at the same venue on the same day
  that the merge model calls one occasion get a main event added by the merge
  (its title and description from the model), with the acts as its program
  items. A main event whose only item is on the same day with a nearly
  identical title (similarity ≥ 0.7) is folded into one entry.
- **Cleanup:** events whose last day is before yesterday are deleted.

## Source (`data/sources.json`)

`{"schema_version": 1, "updated_at": "<UTC>", "sources": [...]}`, written by
discovery and updated by every events run (ADR-004).

| Field | Rule |
| --- | --- |
| `url`, `domain` | page that lists the events; `domain` without `www.` |
| `name`, `note` | short name and remark from discovery (e.g. "paginated with ?page=2") |
| `kind` | `municipality`, `club`, `venue`, `calendar`, `press`, `other` |
| `places` | municipalities the source covers |
| `origin` | `whitelist`, `discovery` or `crawl` (found incidentally during an event run) |
| `status` | `active`, `blacklisted` or `dormant`; the blacklist file always wins |
| `rating` | 1–5 from discovery (5: current dates as text, updated often), `null` if not rated |
| `update_frequency` | `weekly`, `monthly`, `rare`, `unknown` |
| `first_seen`, `last_checked` | first time known, last discovery check |
| `hits`, `last_hit` | events found on this source in total; basis for whitelist suggestions (≥ 3 hits) |
| `last_swept`, `last_result`, `empty_runs`, `empty_since` | last events run that read the source, what it found there (`events`, `empty`, `unreachable`), the runs in a row without an event and the day of the first of them (optional; older files use `first_seen` instead). After 3 such runs over at least 7 days a source becomes `dormant` (never a whitelist entry): the crawl leaves it out until 28 days after its last sweep, then reads it once more; an event makes it `active` again |

URLs that differ only in a pagination parameter (`os`, `page`, `seite`,
`offset`) are one source: they are combined when the file is loaded (the entry
with the most hits stays, hits are summed, the best rating is kept). Files
without the sweep fields load unchanged (defaults `null` / `0`).

## Run log (`data/runs.json`)

Written by the scheduler after every events and discovery run and every failed
geo, discovery or events run (not in a dry run; `src/letsgau/runlog.py`).
`{"schema_version": 1, "updated_at": "<UTC>", "runs": [...]}`, newest first,
the latest 10 runs per job. Read by the site's "recent changes" page and by
`data/report.md`. A missing or unreadable file is started anew; deleting it
only empties the page and the report until the next runs.

| Field | Rule |
| --- | --- |
| `job`, `started`, `ok`, `error` | `geo`, `discovery` or `events`; UTC start of the stage; whether it succeeded, else why not (≤ 500 characters) |
| `seconds`, `usage` | duration of the stage; AI usage as in `state.json` |
| `events_total` | events run: stored events after the merge |
| `added`, `cancelled`, `postponed` | events run: events that were new, newly cancelled or moved, each `{id, title: {de, en}, date}` (first day); `postponed` names the event at its old date (its `postponed_to` in `events.json` leads to the new one) |
| `updated`, `deleted` | events run: counts of events updated and of past events deleted |
| `merged` | events run: duplicates merged, as `new title -> stored title` |
| `excluded`, `rejected` | events run: `{title, reason}` of events removed or dropped by topic, title pattern or as offers, and of candidates the validation dropped |
| `sources_read`, `sources_with_events`, `sources_unreachable` | events run: sources a call read, those with an event, and the URLs that could not be read |
| `warnings`, `notes` | batch errors, whitelist sources a batch did not check; the AI's free-text remarks per batch |
| `sources_added`, `instagram_added` | discovery run: new sources (URLs) and Instagram accounts |

Every list holds at most 60 entries.

## Schema changes

Any change to these schemas requires a migration of the existing JSON files on
the `data` branch in the same pull request.
