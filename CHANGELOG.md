# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Language switcher in the header shows the German and British flags instead of `DE`/`EN`.
- GoatCounter: the first page of a browser session also sends one `visit` event
  (remembered in `sessionStorage`), so the dashboard shows the number of visits next to
  the page counts, which add up every day a visitor opens; the privacy pages say so.
- Run log: every events and discovery run (and every failed run) is logged to
  `data/runs.json` (latest 10 per job), and `data/report.md` on the `data` branch is
  rewritten as the operator's diagnostics report: what needs attention, run health,
  candidates dropped with the reason, merged duplicates, source and Instagram health,
  and what waits for review (ADR-007).
- Site: a "Letzte Änderungen" / "Recent changes" page (`/de/neu/`, `/en/new/`, linked
  next to "Zuletzt aktualisiert" in the footer, `noindex`) lists the new, cancelled and
  moved events of the latest runs, each linked to its day.

### Changed

- A weekly meeting stored only with its first and last date (a dance group from September to
  January) is listed on its weekday with its next dates, no longer on every day.
- Courses over several sessions that are booked as a whole (language, yoga, swimming, weekend
  courses) are no longer listed, whoever offers them; talks and single-day workshops stay. The
  crawl reports them as the new kind `course_series`, which is dropped like `offer`; an
  `excluded_topics` entry of the bundled instance removes the stored ones on the next events
  run. The topic check of the merge now sees the dates of each event.
- Bundled instance: a club's plain meal or get-together in its own clubhouse
  (Weißwurstessen im Trachtenheim) counts as a members' event and is excluded; stored ones
  are removed on the next events run.
- Events that end by 06:00 no longer count for the day they end on: a party from 21:00 to
  04:00 is listed on its first day only, with its times, instead of as a two-day event
  without a time. The calendar feed and JSON-LD give the end on the correct day.
- Bundled instance: Bible and faith meetings (Bibelgespräch, Bibelkreis, Kinderbibeltag,
  prayer groups, faith courses) are excluded by title patterns and an `excluded_topics`
  entry; stored ones are removed on the next events run. Other parish events stay.
- Models: discovery and the event crawl use `claude-sonnet-5-6` instead of
  `claude-sonnet-5-5` (same price); the Claude Code CLI is pinned to 2.1.355, which knows
  the model. API mode rejects answers that were cut off or did not match the schema.
- Discovery: a source the AI cannot tie to one of the municipalities (often a page in a
  neighbouring town) gets no places instead of the places of its batch, so the crawl never
  reads it for the wrong ones.
- Run log: the notes of the discovery AI calls are kept in `data/runs.json` and listed in
  `data/report.md` under the latest discovery run; before they were only in the Actions log.
- Events prompt: an event made for seniors says so in its title and description
  ("Mittagessen für Senioren", not "Einladung zum gemeinsamen Mittagessen"), also when
  only the organizer or source page shows it.

- SEO: the start pages (`/de/`, `/en/`) are their own canonical instead of pointing to
  today's dated page, which is gone after its day; the sitemap lists the start pages, the
  day pages of the next 7 days and the content pages instead of every displayed day.
- `docs/CONCEPT.md` is translated from German to English, so all repo docs are English;
  German stays only in website content (`i18n/de.yaml`, `instance/content/*.de.md`).
- Docs brought up to date with the code: CONCEPT (region as a list of municipalities,
  Instagram, page cache, run log; the phase plan marked historical), ARCHITECTURE,
  DATA_MODEL (all data files, `kind`, merge rules, run log), OPERATIONS (removed miss
  counter, 404 and recent-changes pages, the report), README, CLAUDE.md and the folder
  READMEs; ADR-006 records the switch from the drive-time area to municipalities and
  supersedes ADR-002's OpenRouteService part; ADR-007 records the run log and report.
- Instance: `letsgau.de` (this site) is blacklisted so it is never read as a source.
- Content: the about page explains duplicates, cancellations, moved dates and the
  search for new sources; the missing-event page no longer says the AI cannot read
  flyers at all and mentions that older Instagram posts are not read. Both pages describe
  timings only vaguely (no exact crawl or discovery schedule).
- Instance: 4 new Instagram candidates for the profile check.
- Instance: 1 new Instagram candidate for the profile check.
- Instance: 3 new Instagram candidates for the profile check.
- Merge: an act that the merge had grouped as a program item and that the crawl reports
  again on its own (under a new id) now lands in the item instead of showing up twice
  (Overhead Compartment at the Juze anniversary). Duplicates already stored are merged on
  the next events run.
- Bundled instance: Instagram account `bijoucaferose` (Bijou Café, Schongau) added.
- Link preview of the start page matches the printed card: title "Eventkalender für
  Schongau", description "Konzerte, Märkte, Sport und Kultur in Schongau und Umgebung. Ohne
  App, ohne Anmeldung, ohne Werbung." (`index_title`, `index_description` now take
  `{label}`), and a new `instance/share.png` in the card's design.
- Day pages share the same wording with their date first: "Samstag, 14. November 2026 ·
  Eventkalender für Schongau" and "102 Events. Konzerte, Märkte, Sport und Kultur in Schongau
  und Umgebung. Ohne App, ohne Anmeldung, ohne Werbung." ("1 Event." in the singular).

### Changed

- The event row shows where in the place an event is: the venue name before the place
  ("Marienplatz, Schongau"), or the venue name alone if it already contains the place
  ("Löwenhof Schongau"). A long venue name is cut, the place stays. The details show the
  venue line only with an address.
- Removed the event status `unconfirmed` ("Nicht mehr bestätigt") and the `misses`
  counter: a missing hit in the AI search is no evidence that an event was dropped, and
  the badge mostly showed false alarms (Instagram events, long-running events and series).
  The config option `events.unconfirmed_after_misses` is gone. Migration: stored events
  load with `unconfirmed` read as `scheduled` and without `misses`; the next events run
  writes `data/events.json` without both.
- JSON-LD events always carry `endDate` (the start day when no end is known), for Google
  Search Console's Events report. `image`, `performer`, `offers` and `organizer` stay out
  because the data has no such fields.
- Bundled instance: self-help and support groups (Selbsthilfegruppe, Anonyme Alkoholiker,
  grief groups) are excluded by title patterns and an `excluded_topics` entry. The worship
  rule no longer removes events that only include a short devotion as one programme item
  (an Advent walk with an Andacht).

### Added

- Site: a `404.html` forwards missing pages (e.g. a day that has passed) straight to the
  start page in the same language instead of GitHub's "not found" page.
- Merge: acts of one occasion announced separately (e.g. each band of the Juze
  anniversary in its own Instagram post) are grouped. The merge model names the occasion,
  the merge adds a main event and makes the acts its programme items. A stored programme
  item keeps its link when the crawl finds it again.
- The merge without AI (`no_ai`) no longer crashes when there are occasion groups.
- Merge: two sources of one occasion with slightly different titles and start times
  ("25 Jahre Plantsch – Geburtstagsfeier" 09:00, "– Jubiläumsfeier" 11:00) count as the same
  event (merge prompt), and a main event's only, nearly identically named item is folded
  into it.
- Merge: a title is also compared without its bracketed addition ("Weihnachtsmarkt Schongau
  (Auftritt Blaskapelle Hohenfurch)" vs. "Schongauer Weihnachtszauber"). That score is capped
  below the automatic-merge threshold, so such pairs go to the AI tie-break and are never
  merged on it alone.

### Changed

- Day pages: categories and grouping moved into a filter panel (bottom sheet on phones,
  dialog on desktop), opened by a "Filter" button next to Heute/Morgen that shows the
  number of active filters. Active filters appear as a row above the list; tapping one
  removes it. The old filter strip under the header is gone.
- Filter panel: grouping comes first; the button reads "Anzeigen" without an event count
  (the count would only hold for the current day); the categories are headed "Nach
  Kategorie filtern".

### Added

- `site.share_image`: a PNG (1200 x 630) for link previews (`og:image`, large Twitter
  card); the bundled instance ships `instance/share.png`.
- `apple-touch-icon` and `site.webmanifest` (icons 192/512 px) for "add to home screen".
- `{{ mail_link() }}` in content pages: the contact address is assembled by a small
  script (`static/mail.js`), so the HTML never contains it in plain form; without
  JavaScript it reads "user [at] domain [dot] tld".

### Changed

- Go live (#106): the bundled instance sets `site.indexing: true`. The imprint and the
  feedback page always carry `noindex` and are left out of the sitemap.
- About page: a short paragraph points organizers to "Fehlt mein Event?".
- The operator's name in the imprint comes from the repository variable `IMPRINT_NAME`
  (`LETSGAU_IMPRINT_NAME` in the build), so it is no longer in the public repository;
  `LICENSE` and `pyproject.toml` name the GitHub account instead.

### Removed

- The changelog page (`/<lang>/changelog/`, "Änderungen" in the footer): too technical
  for visitors. `CHANGELOG.md` stays in the repository.

### Fixed

- Merge: a crawled event that matched another new one, which the AI then merged into a stored
  event, follows it there instead of being added next to it (the derby EC Peiting – ESV
  Kaufbeuren was listed twice). Duplicates of a new event on an excluded topic are dropped
  with it.
- Merge: a tie-break pair of two programme items of the same main event names that event, and the prompt says such items in one slot are usually one act from two sources; the log lists every tie-break decision.
- Merge: stored events with the primary tag `seniors` go to the merge model's classification
  in every run, and a demoted `seniors` tag is dropped, so a wrong tag from one extraction no
  longer sticks (the Schongauer Weihnachtszauber was listed under "Senioren").
- Crawl: a stored act confirmed again (`known_seen`) can name its known multi-day event in `parent_ref`, so acts stored as events of their own before are linked too.
- Crawl: an act found on another source (a choir "auf dem Weihnachtsmarkt" in a music school calendar, a band's date list) becomes a programme item of the known multi-day event it is part of: the crawl prompt lists the known multi-day events and `parent_ref` may name one; the merge turns a previously stored standalone entry into that item.
- A stored event that `excluded_title_patterns` removes is no longer added back by the
  crawl's `known_seen` answer (a bowling league match survived a live run that way).

### Changed

- Bundled instance: imprint filled in (name and contact email `letsgau@tutamail.com`,
  per § 18 MStV); `site.contact_email` set. The about page lists the municipalities as
  "in den Gemeinden A, B, C und D" (`municipalities` in content pages is joined with the
  page language's "und"/"and").
- Bundled instance: the about page tells why the site exists, who is behind it (private,
  no ads, own costs, area kept small) and how it was built (Claude Code, GitHub Pages,
  open source); no `[TODO]` markers are left in `instance/content/`.
- Bundled instance: church services of any kind (masses, Gottesdienst, Christmette,
  Rorate, devotions, rosary, adoration, confession) are excluded, by title patterns and an
  `excluded_topics` entry; stored ones are removed on the next events run. Church concerts,
  processions, pilgrimages and parish festivals stay.

### Removed

- Postponed events are hidden completely on the site (day pages, search, JSON, iCal,
  JSON-LD); the event at its new date stays. (#127)
- The folded "Regelmäßiges & Kurse" box on the day pages: routine entries and courses are
  listed with the other events again (`Event.kind` stays, offers are still dropped).

### Changed

- Bundled instance: only sports events with spectators. Title patterns drop bowling
  (Kegeln) league matches, youth teams (U7–U23) and reserve/lower teams (1b, Herren 2,
  2. Mannschaft); an `excluded_topics` entry keeps only first-team home games in spectator
  sports (ice hockey, football, basketball, handball, volleyball), plus tournaments, races
  and sports festivals.

### Added

- Site footer: below "Zuletzt aktualisiert" a small line with the latest run of the
  events, discovery and geo jobs, ✓ when it succeeded, ⚠ (with the last successful run as
  tooltip) when it failed. `data/state.json` gets `last_failed`. (#128)
- `sources.venues_file` (`instance/sources/venues.yaml`): venues and the place they are in.
  A known venue overrides the place the AI gave a new event, and stored events are moved
  (or dropped, for `place: null`) on the next events run. Seeded with Gasthof Janser
  (Schwabniederhofen), the Jakob-Pfeiffer-Haus and two Herzogsägmühle venues.
- Events get a `kind`: `event`, `routine` or `course`. The crawl reports it, and entries it
  calls `offer` (menu specials, discounts, opening hours, appointments) are dropped.
  Known events found again get their kind from the crawl too (an offer is removed); the
  merge model classifies the rest once and re-checks the primary tag of new events (e.g. a
  Christmas market is not *Senioren*), but never removes anything.
- Job summary: one line with the share of each kind and of religion as primary tag in the
  display window, and the number of offers dropped.
- Review of 2026-11-15 (`docs/reviews/2026-11-15-product-review.md`): cost, Instagram API
  use, design, event quality and feature suggestions.
- `region.municipalities[].separate`: districts that count as an area of their
  own (own group on the website, own entry in the crawl and discovery prompts,
  never merged with events of the parent municipality). The bundled instance
  lists Herzogsägmühle under Peiting and Schwabniederhofen under Altenstadt.
- Bundled instance: Peiting (86971) and Hohenfurch (86978) added to
  `region.municipalities`.
- `site.goatcounter`: optional cookieless visitor counting with GoatCounter.
  When set, every page loads its script and the privacy page describes what is
  counted; empty (the default) keeps the site free of any external script.
- `excluded_title_patterns`: case-insensitive regular expressions on the
  German title; matching events are dropped by the crawl's validation and
  removed from the stored events by the merge, without asking the AI. The
  bundled instance lists annual general meetings, rehearsals, confirmation
  classes, club Christmas/St. Nicholas/year-end parties and shooting practice.
- Page cache (`data/pages.json`, `src/letsgau/pages.py`): in sweep mode every
  whitelist and known source is downloaded as text first. Unchanged pages
  reuse the events read from them before (no AI call), changed pages go to a
  *page* call without web access (`prompts/events.md`, mode `pages`), and only
  pages that cannot be read as text (JavaScript calendars, PDFs, blocked
  downloads) are still swept by the agent. Re-checks skip events whose source
  page was read as text in the same run.
- Instagram pre-screen (`instagram.prescreen`): a text-only call to the merge
  model drops posts whose caption is clearly not about an upcoming event before
  their images are read.
- Instagram candidates file (`sources.instagram_candidates_file`): unconfirmed
  accounts, proposed by a scheduled Claude Code session
  (`prompts/instagram_session.md`) whose web search finds usernames that the
  pipeline's search does not; the events and discovery runs check each one
  against its profile. Discovery stores the venues it saw in
  `data/instagram.json` (`venues`) as input. The AI lookup call is off by
  default (`instagram.ai_lookup`).
- Instagram lookup: after the passes of each batch, discovery runs a separate
  call (`prompts/instagram_lookup.md`) that lists the cafés, bars, pubs, clubs
  and venues of its municipalities and searches "<name> <town> instagram" for
  each. Every account discovery finds, and every mined account never read yet,
  is now checked against its profile before it is kept; a username that is
  only the bare place name (e.g. `schongau`) no longer counts as proof.
- Instagram candidates: discovery's venues pass searches "<name> <town>
  instagram" for cafés, bars and venues without a known account and reports
  the names directory sites give as `instagram_candidates`. Each candidate is
  checked against its profile (Graph API: name, biography, website) and kept
  only if it names the municipality or links the organiser's website; rejected
  names are stored in `data/instagram.json` (`rejected`) and retried after 180
  days.
- Discovery collects Instagram accounts: every call reports the accounts of
  local organisers it came across, and the venues pass looks for those of
  cafés, bars, clubs and venues on purpose. New accounts go into
  `data/instagram.json` and are read by the next events run. With more mined
  accounts than `instagram.max_accounts_per_run`, the least recently read go
  first, so all of them take turns.
- The Actions list names each run by what it does: the job and "(dry run)" for
  *Run*, "daily" for scheduled runs, the places for *Crawl check*, the minutes
  for *Geo check*.
- Instagram: the events crawl reads recent posts of Instagram business and
  creator accounts (Graph API Business Discovery; secrets
  `INSTAGRAM_ACCESS_TOKEN` and `INSTAGRAM_USER_ID`). Accounts come from
  `sources.instagram_file` and are also mined from links on pages the crawl
  reads. New posts (caption and images) are read by the AI once and cached in
  `data/instagram.json`; settings in the new `instagram` config section.
- `window.store_days` (default 180): events the AI sees anyway up to this far
  ahead are kept instead of dropped; searching still stops at `crawl_days`,
  the website still shows `display_days`, the feeds contain all events.
- Flyer cache `data/flyers.json`: flyer files are fingerprinted (SHA-256) and
  read by the AI only once; unchanged files reuse their stored events.
- Merge: events with the same day, start time and place always go to the AI
  duplicate check (also when the titles share few words), including pairs
  already stored, which cleans up existing duplicates.
- A manual `events` run also rebuilds the site; the deploy job is skipped
  instead of failing when no site was built.
- Flyer pages: `instance/sources/flyers.yaml` (`sources.flyers_file`) lists pages
  whose programme is only in posters, brochure images or PDFs. The crawl
  downloads their images/PDFs (robots.txt respected, logos and icons skipped)
  and one AI call per page reads them without web access. Starts with Reaktor,
  Brauhaus, the parish newsletter and the Schlossbergler club calendar.
- New website look: green header band with brand icon, date cards and search,
  one colour per category (chips, card stripe, tags; mapped from the configured
  tags), events as cards with place pin, section icons, nicer pager, footer and
  content pages, refined dark mode. Days without events are dimmed in the date bar.
- `depth` config section for more thorough runs. Discovery makes three focused
  passes per batch (official calendars, clubs, venues), each with a German
  query checklist per municipality and a coverage report per category, which
  ends up in the *Coverage* section of `data/suggested.md`. The event crawl
  splits each batch into source sweeps that read every known source completely
  (no cap of 12) and one open search with a query checklist per month, topic
  and district.
- The *Crawl check* workflow also runs discovery (into a throwaway `data/`).
- `site.indexing` switch: `false` puts `noindex` on every page and stops inviting
  crawlers in robots.txt, to keep a site out of search results until it is ready.
- Geo retries the whole Overpass instance list up to three times (waiting 60 s,
  then 120 s) when every public instance is at capacity.
- Phase 7 discovery: Opus finds and rates sources per batch of
  municipalities (`prompts/discovery.md`), `data/sources.json` with origin,
  rating, update frequency and hits, whitelist synced in, blacklist enforced,
  `data/suggested.md` with whitelist and blacklist candidates (ADR-004); the
  events stage uses known good sources per batch and counts hits; forced after
  a geo change.
- Phase 6 scheduler and workflow: `--job auto` runs only due jobs (catch-up
  of missed runs, frequency changes apply at once, discovery forced after a
  geo change, build after every events run), a failing stage does not stop the
  build; `last_run` in `state.json`; job summary with event changes and AI
  usage. Workflow `run.yml`: daily cron, "Run workflow" button with job choice
  and dry run, concurrency group, `data` branch worktree and bot commit, Pages
  deploy.
- Phase 5 AI readability: schema.org `Event` JSON-LD on every day page
  (program items as `subEvent`), `llms.txt`, public `data/events.json`,
  iCalendar feeds per language, `sitemap.xml` with hreflang, `robots.txt`
  allowing AI crawlers, Open Graph and description per day.
- Phase 8 content and wrap-up: content pages from `instance/content/`
  (about, "Why is my event not here?", imprint, privacy) in DE and EN with
  values filled from the config and `[TODO]` markers listed by `letsgau check`;
  feedback page (form service or `mailto:` fallback, honeypot, link to the issue
  forms); changelog page; `CNAME` from `base_url`; `letsgau init` creates a
  fresh instance from `examples/instance/` (interactive or with options).
- Phase 4 website (`letsgau run --job build`): day pages DE/EN for
  `display_days` with coverage sentence, quick links, date bar with counts,
  sections (all day collapsed, morning, afternoon, evening), expandable events
  with sources, opening hours, program items and status; tag chips with
  include/exclude, search, grouping by time/category/place, swipe, sliding
  header, settings in `localStorage`; everything readable without JavaScript.
  New option `site.timezone`. Workflow `site-check.yml` (Lighthouse, curl).
- Phase 3 merge and status: fuzzy matching of crawled and stored events (dates,
  municipality, start time, normalized titles), one Haiku call per run for
  unclear pairs and the topic check of new events (`prompts/merge.md`),
  `misses`/`unconfirmed` for events not found again in crawled municipalities,
  cancellations and postponements from the crawl, cleanup; merge summary in the
  log (also with `--dry-run`). AI steps can run without web tools.
- Whitelist URL templates with `{municipality_slug}` (one URL per municipality)
  and `letsgau sources [--check]` (instance whitelist updated accordingly).

- Phase 2 event crawl (`letsgau run --job events`): places in batches of
  `places_per_request`, one AI call per batch with `prompts/events.md`, answers
  forced into a JSON schema and validated with Pydantic (28-day window, places
  in the area, tags from the list, exactly one primary tag and source, no
  blacklisted source); invalid entries are dropped and logged.
- AI runner for both modes: Claude Code headless (`claude -p --json-schema`,
  only WebSearch/WebFetch, blacklist as WebFetch deny rules, API keys removed
  from its environment) and the Claude API (`web_search_20260209` /
  `web_fetch_20260209` with `blocked_domains`, strict `submit_result` tool).
- Search budget (`max_web_searches_per_run`) spread over the batches, runtime
  limit, whitelist check per batch, usage in `data/state.json`.
- Models `Event` and `EventsFile`; id-based merge into `data/events.json`
  (sources appended, past events deleted); fuzzy matching follows in Phase 3.
- `whitelist.yaml` entries take optional `places`.
- Places get their `municipality` (OSM `admin_level=8`) in the geo stage; the
  crawl batches by municipality (districts like Herzogsägmühle are searched
  with Peiting), `--limit-places` counts municipalities.
- Workflow `crawl-check.yml`: live dry run of the crawl on GitHub Actions with
  the `CLAUDE_CODE_OAUTH_TOKEN` secret; `LETSGAU_RECORD_DIR` saves raw answers.

- Phase 1 geo stage (`letsgau run --job geo`): OpenRouteService isochrone
  (`driving-car`) via the new HeiGIT host `api.heigit.org/openrouteservice`,
  places from the Overpass API, drive times from the ORS matrix; writes
  `data/places.json`, `data/state.json` and `geo/isochrone.geojson`.
- Geo fingerprint of center and drive time: recompute only on change, then
  `state.json` gets `force_discovery`; changing only the place filters reuses
  the stored isochrone. `--force` recomputes anyway.
- `include_places` (looked up by name in OpenStreetMap) and `exclude_places`.
- Pydantic models `Place`, `PlacesFile` and a first `State`.
- Workflow `geo-check.yml`: live geo check on GitHub Actions (manual or on
  changes to the workflow) with the `ORS_API_KEY` secret; prints the place list
  and uploads re-recorded fixtures.
- `.env` is loaded by `letsgau run`; tests replay ORS/Overpass fixtures
  (`tests/fixtures/geo/`) with a script to re-record them.

- Phase 0 scaffold: repository structure, `pyproject.toml`, Ruff, pytest and CI.
- `instance/config.yaml` loaded and validated with Pydantic; errors report
  file, line and field.
- CLI `python -m letsgau` with `check`, `run` and `init` (stages are stubs).
- First versions of `README.md`, `CLAUDE.md`, `docs/ARCHITECTURE.md`,
  `docs/CONFIGURATION.md`, `docs/DATA_MODEL.md`, `docs/OPERATIONS.md`.
- Specification `docs/CONCEPT.md` and task list `docs/ISSUES.md`.
- Issue forms for bug, feature request and source suggestion.

### Changed

- Crawl prompt: a definition of "event" (special services that count, such as the
  Christmette or a Festgottesdienst with choir), the `kind` field, and tag rules: *Senioren*
  only for events made for older people, *Religion* as primary tag only for worship, a
  commemoration is not *Kunst & Kultur*.
- Instance: the Peiting youth centre's Instagram account is read on every run.
- A source becomes `dormant` only if its 3 runs without an event span at least
  7 days (new `empty_since` in `sources.json`, optional). Manual runs close
  together no longer pause new sources; sources paused by a shorter streak are
  read again.
- Bundled instance: further pages of the Peiting tourism calendar and the
  Herzogsägmühle events page on the whitelist, the Hohenfurch newsletter PDF
  as a flyer source.
- Instance: 15 new Instagram candidates for the profile check.
- "Fehlt mein Event?": a short note on Instagram collaboration posts (only the first
  named account can be read) and the post limit per account (new content placeholder
  `{{ instagram_posts }}`).
- Instance: `instagram.posts_per_account` 6 -> 10, so busy accounts lose fewer posts
  between two events runs.
- The daily Run workflow starts at 02:00 UTC instead of 04:17 UTC.
- Category filter: "Zurücksetzen" looks like an action, not a category (no pill,
  muted, with a cross, at the end of the row).
- Start page (`/de/`, `/en/`) and `/`: title and share preview without a date
  ("Was ist los in und um <region>?") and the general address as `og:url`, so a
  link shared on WhatsApp no longer shows the day it was shared. Dated pages keep
  their date; for search engines the dated page stays canonical.
- Phone: the header no longer slides in and out. The search row and the date bar
  stay pinned (about 130 px); coverage line, info links, Heute/Morgen and the
  category tools scroll away with the page. This removes the empty gap at the top
  and the flicker on small scroll movements.
- Phone: after scrolling down, the header that slides back in is slim (search row
  and date bar, about a seventh of the screen instead of half); coverage line, info
  links, Heute/Morgen and the category tools return at the top of the page.
- Browser tab titles name the page: "<site> - Samstag, 14. November 2026 - Events
  rund um <region>", "<site> - Über die Seite - …", and "<site> - Suche: <query> - …"
  while search results are shown.
- Website: the end date ("bis 20.12.", "letzter Tag", "noch bis …") is shown only for
  events that run on every day from start to end (Christmas market, exhibition,
  festival weekend). A series with gaps (weekly market, course, film screenings)
  shows no end date, because its last stored date was often just the end of the
  crawl window; its details list the next three dates ("Weitere Termine: …").
- `docs/CONCEPT.md`: discovery uses Sonnet (as configured), not Opus.
- Docs: `ARCHITECTURE.md` rewritten from the current code (page cache,
  flyers, Instagram, sweeps and re-checks; every module; Sonnet for
  discovery), `prompts/README.md` lists every prompt, `docs/ISSUES.md` moved
  to `docs/archive/`, ADR-005 got a status note, and outdated statements in
  `OPERATIONS.md` and `README.md` were corrected.
- Code structure: the crawl's flyer calls moved to `flyers.py`, its Instagram
  step and the candidate check (from `discovery.py`) to `instagram.py`;
  helpers that were copied between modules (URLs, prompt templates, JSON
  files, logging) live in `util.py`. No behaviour change.
- Open search: runs every other events run by default (new option
  `depth.open_search`: `every_run`, `alternate`, `off`), and every checklist
  query carries the municipality's postcode (`Altenstadt Veranstaltungen
  86972`), so places of the same name elsewhere no longer crowd out the
  results.
- The Anthropic SDK is an optional extra (`pip install -e '.[api]'`), needed
  only for `ai.auth: api_key`; the Run workflow installs it only when
  `ANTHROPIC_API_KEY` is set.
- Crawl answers: known events found again are listed by id in `known_seen`
  (status, and date or time only if they changed) instead of being written
  out again with title and description in two languages; page, sweep and
  re-check calls get the known events of their sources with their ids. Only
  new events are written out in full.
- Sources: every events run stores what it found on each source it read
  (`last_swept`, `last_result`, `empty_runs` in `sources.json`); after 3 runs
  in a row without an event a source becomes `dormant` and is skipped until
  28 days after its last sweep, then read once more. URLs that differ only in
  a pagination parameter (`?os=0` / `?os=10`) are now one source.
- Workflows: GitHub Actions bumped to their current majors (Node 24; no more
  Node 20 deprecation warnings), and the Claude Code CLI is pinned
  (`CLAUDE_CODE_VERSION`, 2.1.323) instead of installing the latest release
  on every run.
- Instance: 2 new Instagram candidates for the profile check.
- Region: `region.municipalities` (name and/or postcode each) replaces the drive-time area; the geo stage reads the places of each municipality from OpenStreetMap and no longer needs an OpenRouteService key. Old `places.json` files still load.
- The header line names only the places: "Events in <center> und <places>"
  (center label plus `region.include_places`), without drive time and days.
- The excluded-topics check also covers stored events, so a topic added later
  removes what is already in the calendar.
- Events prompt: public courses, workshops and talks are events (one entry per
  course; read every page of a course list); a "seniors" category is used for
  events made for older people when the instance has it.
- Instance: members-only events excluded, a "Senioren" category, the vhs course
  search as a whitelist source, up to 100 Instagram accounts per run.
- Instance: 3 new Instagram candidates for the profile check.
- The coverage sentence names the places added with `region.include_places`
  ("… und in <place>"), since they lie outside the drive time.
- Instance: a neighbouring municipality is added with `region.include_places`.
- Day list: the time column shows only times (start, and the end time or
  closing time below it); how long a multi-day event runs is a badge in the
  tag line ("→ bis 5.12.", "letzter Tag" on its last day).
- Instagram lookup session: per-place searches only for cafés, bars, venues and
  event organisers (clubs are covered by the general searches), no place
  searched twice, chains and delivery services skipped, a numbered branch if
  the month's exists, and the session merges its own pull request (every
  candidate is checked against its profile before it is read).
- Instance: 6 new Instagram candidates for the profile check.
- Instagram lookup session: the cafés and bars of the municipality's directory
  are searched first, before known club and venue sources.
- Instance: 14 new Instagram candidates for the profile check.
- Instagram lookup session: the venue list also comes from the known venue and
  club sources and the municipality's own restaurant directory, so it works
  before discovery has stored any venues.
- Instance: 2 new Instagram candidates for the profile check; tests no longer read the
  instance's candidates file.
- Instagram lookup: the discovery passes list the cafés, bars and venues they
  saw (`venues_seen`, the venues pass from the municipality's directory), and
  the lookup call gets one fixed search per place instead of a free task; the
  log shows known accounts that were checked and kept, with the evidence.
- Instance: ten more Instagram accounts in the list (cinema, brewery, cafés,
  beer garden, markets, clubs), found with `site:instagram.com` searches.
- Discovery's Instagram searches use `site:instagram.com <town> …`; plain
  searches like "<town> Café Instagram" returned no Instagram links.
- Discovery's venues pass runs three Instagram searches per municipality (cafés,
  bars, clubs) and takes account names from the links in the search results;
  cafés, bars and pubs are reported even without known events.
- Cheaper discovery: the default model is Sonnet instead of Opus
  (`models.discovery`), `depth.discovery_searches_per_request` is 20 instead
  of 30, and known sources that are whitelisted or were rated or hit in the
  last 90 days are only listed in the prompt, not opened and reported again;
  older ones are re-rated.
- Instagram: the step runs last in each batch, so accounts found by the
  batch's other calls are read in the same run.
- Content pages (about, missing event) say that Instagram business and creator
  accounts are read, but not Facebook or other social networks.
- Instance: four more Instagram accounts in the list (a pub, a cinema, a bar
  and a café).
- Cheaper discovery: the default model is Sonnet instead of Opus
  (`models.discovery`), `depth.discovery_searches_per_request` is 20 instead
  of 30, and known sources that are whitelisted or were rated or hit in the
  last 90 days are only listed in the prompt, not opened and reported again;
  older ones are re-rated.
- Instagram: the step runs last in each batch, so accounts found by the
  batch's other calls are read in the same run.
- Fewer tokens per events run, same coverage:
  - blacklist entries can be a `url` instead of a `domain`: such a page is not
    read as a known source (for a second front end of an event database that is
    already read elsewhere), while the domain stays usable;
  - re-check calls leave out the known events that a source call of the same
    run reported again, and are skipped when none remain;
  - the open search defaults to 13 searches (one call) instead of 40, and every
    run starts the query checklist at a different point, so over a few runs
    every query is still run.
- Open search: a call that stops before using its searches is no longer asked
  a second time. In a live run the second attempt repeated the same queries and
  found nothing new, at about $0.60 per run.
- Contact form: it is sent in the background and a thank-you message replaces
  the form on the page (the service's raw answer is no longer shown). The email
  address is mandatory, and there is a new type "General inquiry" (the
  default). Without JavaScript the form is posted normally.
- "Why is my event not here?" page: explains why Facebook and Instagram are not
  read, asks for the title and a short description as text (not only date, time
  and place), and that a public calendar only helps if its dates can be read,
  with a simple web-search test.
- `site.contact_email` is optional when `site.feedback_form_endpoint` is set
  (at least one is required). With a form service, the about, missing-event
  and privacy pages and `llms.txt` link the form instead of showing the
  address; the imprint shows the address only if one is set, otherwise the
  form.
- The search field is on every page, not only on day pages. On content pages
  the results replace the page text and link to the events; category filters
  apply only where the category chips are shown.
- The clear button of the search field is a white cross on a light circle
  instead of the browser's blue default.
- Search also matches category names in every language: "Konzert" or
  "concert" finds all events of that category, not only those with the word
  in their title.
- Shorter coverage sentence: "Events within N min of <place> · D days ahead".
- The browser title is the same on every page: site name and region label;
  the day-specific text stays in the description and the Open Graph title for
  previews when sharing.
- Event crawl prompt: regular church services are not events; special
  services and religious occasions are.
- New category `religion` (Religion) in the default tag list; the category
  palette has 12 colours, so up to 12 categories get distinct colours.
- Event crawl: the re-check of the known events of the next days is its own
  call (up to 20 events each) instead of part of the open search. The open
  search budget is split into calls of about 13 searches, each with a part of
  the checklist (the log lists each search query once). Checklist topics include youth centres and live music, and press
  previews count as a source (with the search result when the article is
  blocked).
- The Run workflow uploads every AI answer and, in subscription mode, the
  transcript of each call as the artifact `ai-recordings`; the log lists the
  search queries of each call.
- Category chips are folded by default on phones (until the visitor opens
  them). Grouped by category or place, each group can be folded; the choice is
  remembered. Size budget of `app.js` raised to 12 KB.
- About page template: explains that Instagram and Facebook do not allow their
  pages to be read automatically.
- Search covers all displayed days instead of the current day: results are
  listed by date (earliest first), 50 at a time with a "Show more" button,
  after at least 3 characters. Cancelled, postponed and unconfirmed events are
  marked as on the day pages. Category filters apply to the results. The index
  `data/search.<lang>.json` is written by the build and fetched only when a
  search starts.
- On a phone the search field takes the whole header row while it has focus.
- The category chips can be folded in and out with a "Categories" button; the
  choice is remembered, and the button shows the number of active filters.
- Every page (content pages, feedback, changelog) has the quick links and the
  date bar in the header, so a click on a day leads back to the events.
- "About" and "Is my event missing?" are linked in the header (next to the
  coverage sentence on desktop, below it on a phone) instead of the footer.
- Merge: a series split by weekday ("Market (Fridays)" / "Market (Saturdays)")
  is one event. Weekday words are ignored when comparing titles, events only
  match when they share an actual day, an entry covering only part of a stored
  series keeps the stored schedule and texts, and clear duplicates already in
  `events.json` are merged without the AI. The crawl prompt asks for one entry
  per series with the times per weekday in `opening_hours`.
- Site design in black and yellow: dark header band with a thin yellow line,
  yellow for the selected day, "Today" and buttons; the page itself stays light.
- Date bar: arrow buttons and mouse-wheel scrolling on desktop, so all 21 days
  are reachable; a thin scrollbar without JavaScript.
- Category chips wrap onto several lines instead of scrolling sideways.
- The "Weekend" quick link is removed.
- Day pages show one list instead of time-of-day sections: all-day, multi-day
  and events without a start time come first, then events by start time. The
  "Group by: Time" option is now "None"; category and place grouping stay.
- Event crawl prompt: no summary entries such as a cinema's whole programme;
  each film or event is reported on its own.
- In subscription mode the usage summary shows the cost at API prices (the
  CLI's `total_cost_usd`) instead of 0, as a measure of plan usage;
  discovery usage is saved in `state.json` too.
- `max_runtime_minutes` and the search budget apply per AI call (and stage),
  not per batch.
- The *Crawl check* workflow runs only on demand, no longer on pull requests that
  change a prompt: it uses about as much of the plan as a real run.

### Removed

- `instagram.ai_lookup` and discovery's AI Instagram lookup call
  (`prompts/instagram_lookup.md`): it was off by default since the scheduled
  lookup session replaced it. A config that still sets the key fails
  validation; delete the line.

### Fixed

- Header: when the site was built the day before (the daily run starts late), "Heute" and
  "Morgen" now point to the real today and tomorrow, and past days leave the date bar.
- CI: tests that read the bundled instance config expect Schwabniederhofen as a
  separate district of Altenstadt (they failed after it was added).
- Search: a hit of a multi-day event is still listed on its first day only, but now
  says that it goes on, as on the day pages: an end badge ("bis 20.11.") for an event
  that runs every day, a "+N Termine" badge and the next dates for a series (#119).
- "Fehlt mein Event?": the numbered list was broken by the new Instagram note
  (wrong indentation); the note is now its own list item.
- Phone, light mode: the category/grouping strip is light again (since the pinned
  header it had the dark header background).
- Re-checks skip events whose primary source is an Instagram or Facebook post:
  a fetch gets no content there, so the call could never confirm them (the
  Instagram step re-reads its cached posts instead).
- Merge: an event filed under the wrong municipality now matches its duplicate when
  both name the same venue on a shared source page; a per-day start time from
  `opening_hours` counts for the time check and the same-slot tie-break; a single
  event on a later day of a series at the same start time goes to the tie-break
  when the titles are loosely similar. The members-only topic in
  `excluded_topics` names club parties, rehearsals and closed-group invitations.
- Duplicates: words of the venue name and prefixes like "Film:" no longer
  count when titles are compared; pairs in the same slot that share a source
  page are merged without the AI (they survived a failed tie-break); stored
  pairs with a similarity of 0.5–0.85 also go to the tie-break.
- Duplicates of a series: the merge AI treats a single date that belongs to a
  series in the other entry as the same event (the series is kept); merged
  duplicates keep the categories of both (at most 3). Events organised by a
  parish or church also get the religion tag when another category is the
  main one.
- Markets, exhibitions and other multi-day events with opening hours show that
  day's opening time in the day list, with the closing time below it, and sort
  by it (before: only "until <last day>").
- Social media (Instagram, Facebook, TikTok, …) is never added to
  `data/sources.json`: events from Instagram posts no longer add
  `instagram.com` as a source when hits are counted, discovery answers with
  such URLs are skipped, and existing entries are removed.
- Search results expand like the cards on the day pages: description, venue,
  source and a link to the day (the index has the fields `t`, `v`, `l`).
- Start times that differ between the dates of a film or series: opening
  hours can be given per date (`"days": "2026-11-21"`), which wins over the
  weekday, and the events prompt asks for them instead of a weekday pattern or
  one time for all dates. A fresh crawl result updates the stored opening hours
  also when the stored event keeps its longer schedule.
- Films and other events shown on several days at a different time per day
  show that day's start time in the day list (with "to <last day>" below)
  and sort among the timed events; their details say "Today 20:00" instead
  of "Open today 20:00–20:00".
- Social media (Instagram, Facebook, TikTok, …) is never added to
  `data/sources.json`: events from Instagram posts no longer add
  `instagram.com` as a source when hits are counted, discovery answers with
  such URLs are skipped, and existing entries are removed.
- Search results expand like the cards on the day pages: description, venue,
  source and a link to the day (the index has the fields `t`, `v`, `l`).
- Start times that differ between the dates of a film or series: opening
  hours can be given per date (`"days": "2026-11-21"`), which wins over the
  weekday, and the events prompt asks for them instead of a weekday pattern or
  one time for all dates. A fresh crawl result updates the stored opening hours
  also when the stored event keeps its longer schedule.
- Films and other events shown on several days at a different time per day
  show that day's start time in the day list (with "to <last day>" below)
  and sort among the timed events; their details say "Today 20:00" instead
  of "Open today 20:00–20:00".
- Social media (Instagram, Facebook, TikTok, …) is never added to
  `data/sources.json`: events from Instagram posts no longer add
  `instagram.com` as a source when hits are counted, discovery answers with
  such URLs are skipped, and existing entries are removed.
- Search results expand like the cards on the day pages: description, venue,
  source and a link to the day (the index has the fields `t`, `v`, `l`).
- Start times that differ between the dates of a film or series: opening
  hours can be given per date (`"days": "2026-11-21"`), which wins over the
  weekday, and the events prompt asks for them instead of a weekday pattern or
  one time for all dates. A fresh crawl result updates the stored opening hours
  also when the stored event keeps its longer schedule.
- Films and other events shown on several days at a different time per day
  show that day's start time in the day list (with "to <last day>" below)
  and sort among the timed events; their details say "Today 20:00" instead
  of "Open today 20:00–20:00".

