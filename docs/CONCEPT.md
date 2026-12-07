# Let's Gau – AI event calendar concept

Nov 8, 2026 · @Matthias · updated Dec 5, 2026 to the implemented state; translated from German

> **Status:** all phases of version 1 are implemented. This document describes the
> what and why; where the implementation differs from the original draft (the area as
> a list of municipalities instead of a drive-time radius, Instagram, the page cache,
> the run log), it has been brought up to date. The technical details are in the
> reference docs in `docs/` (ARCHITECTURE, DATA_MODEL, CONFIGURATION, OPERATIONS) and
> in the ADRs. The implementation plan below is historical.

## Overview

Let's Gau is an open-source event calendar. Twice a week an AI collects all publicly findable events in a configurable list of municipalities (default: Schongau, Altenstadt, Peiting and Hohenfurch). The result is a static, mobile-friendly website with one view per day for the next three weeks.

This document is the build brief for Claude Code. It describes the what and why concretely enough that the repository can be implemented from it in phases (see the implementation plan).

**Goals**

- An overview that is as complete as possible, including small things: concerts, a painting evening in a café, boxing, ice hockey, markets, the Leonhardi ride.
- Only the core facts per event: title, place, date, time, short description, tags, source.
- Equally usable for people on their phones, for Google and for AI assistants like ChatGPT or Claude.
- Usable for any region: the municipalities are in the configuration, the repo is open source.
- Runs without its own server and almost for free: GitHub Actions, GitHub Pages, Claude via the subscription (Claude Code) or the API.
- Thoroughly documented, for people and for AI assistants, with Mermaid diagrams.

**Non-goals for version 1**

- No reading of Facebook. Instagram is read by now, but only business and creator accounts via the Graph API (Business Discovery), see the event crawl.
- No user accounts and no submissions by organisers; sources can only be suggested by email.
- Only German (default) and English.
- Only coarse categories, no sub-tags like ice hockey.
- No archive of past events.

## Architecture

Everything lives in one GitHub repository: a workflow started daily runs a Python pipeline that downloads source pages, flyers and Instagram posts itself, lets Claude read and search, stores the results as JSON on the `data` branch and builds static HTML for GitHub Pages from them. The maintained diagrams are in `docs/ARCHITECTURE.md`.

**Container view**

```mermaid
flowchart LR
  subgraph REPO["GitHub repository"]
    CFG["instance/config.yaml"]
    WF["GitHub Actions<br/>daily + manual"]
    PY["Python pipeline<br/>src/letsgau"]
    DATA[("data/*.json, report.md<br/>branch: data")]
    SITE["site/<br/>generated HTML"]
  end
  OSM["OpenStreetMap Overpass<br/>places of the municipalities"]
  CL["Claude<br/>Claude Code or API<br/>Sonnet, Haiku"]
  IG["Instagram Graph API"]
  WEB["Public websites<br/>municipalities, clubs, venues"]
  PAGES["GitHub Pages<br/>custom domain"]
  U["Visitors on mobile"]
  AI["Google and AI assistants"]
  WF --> PY
  CFG --> PY
  PY <--> DATA
  PY --> OSM
  PY --> IG
  PY --> WEB
  PY --> CL
  CL --> WEB
  PY --> SITE
  SITE --> PAGES
  U --> PAGES
  AI --> PAGES
```

**Flow of a run**

```mermaid
sequenceDiagram
  participant A as GitHub Actions
  participant S as Scheduler
  participant G as Geo
  participant D as Discovery (Sonnet)
  participant E as Event crawl (Sonnet)
  participant M as Merge (Haiku)
  participant B as Site build
  A->>S: start via cron or manually with job=...
  S->>S: read config.yaml + state.json, determine due jobs
  alt municipalities changed
    S->>G: recompute the place list
    S->>D: force discovery
  end
  opt discovery due
    D->>D: three focus passes, rate sources, check Instagram candidates
  end
  opt event crawl due
    E->>E: read changed pages, flyers and Instagram posts; sweeps, re-checks, open search
    E->>M: event candidates as JSON
    M->>M: match against events.json, status, topic filter, occasions, cleanup
  end
  S->>S: log the runs (runs.json), write report.md
  S->>B: build HTML DE/EN, JSON, ICS, llms.txt
  B->>A: commit data/ to the data branch, deploy Pages
```

**Decisions**

| Topic | Choice | Reason |
| --- | --- | --- |
| Hosting | GitHub Pages | free, custom domain, automatic HTTPS |
| Scheduling | workflow runs daily, frequencies in `config.yaml` | changing a frequency means changing one line, not cron syntax |
| Data store | JSON files in `data/` on the `data` branch | free, versioned by Git, separate from `main` (ADR-001) |
| Pipeline | Python 3.12, Pydantic, Jinja2 | easy to read, good validation of the AI output |
| AI | Claude Code headless (default, subscription) or the Claude API, each with web search and page fetch | no search crawler of our own needed; the blacklist becomes `blocked_domains` or a WebFetch block (ADR-003) |
| Reading sources | the pipeline downloads pages, flyers and posts itself and remembers what the AI has already read | an unchanged source costs no AI call (ADR-005) |
| Models | Sonnet for discovery and events, Haiku for duplicates, topics and the Instagram pre-screen | Sonnet is good enough to find sources and costs about half of Opus; Haiku is cheap for matching |
| Frontend | static HTML, one CSS file, a little vanilla JS | fast on phones, readable for AIs without JavaScript |
| Diagrams | Mermaid | renders directly on GitHub, maintainable as text by AIs |

Check current tool versions, model IDs and prices on [docs.claude.com](https://docs.claude.com) before implementing.

**AI access: subscription or API**

- The default is `ai.auth: subscription`. The AI steps (discovery, event crawl and unclear duplicates) then run through Claude Code in headless mode, signed in with `CLAUDE_CODE_OAUTH_TOKEN` from Matthias' Claude subscription. Claude Code uses its own tools for web search and page fetch, and the model is chosen per step with `--model`.
- Claude Code writes its results as a JSON file; the pipeline validates it with Pydantic. The blacklist is in the prompt and is filtered strictly once more afterwards.
- Only Claude Code itself may run with the subscription token. The Python pipeline never calls the Claude API directly with this token.
- The steps without AI (geo, the deterministic merge and the build) are the same Python in both modes.
- Alternatively `ai.auth: api_key`: direct calls to the Claude API with `web_search` and `web_fetch`, billed by usage. This is meant for forks without a subscription, or in case the subscription limits are not enough.
- The subscription is meant for personal use. That fits Matthias' own site; every fork uses its own subscription or its own API key.
- The runs count against the same usage limits as normal Claude use, so the crawls run at night. The job summary shows the duration of each run.

## Configuration

Everything an operator wants to change is in a single `instance/config.yaml`, commented line by line; the source lists (whitelist, blacklist, flyer pages, place corrections, Instagram accounts) are separate files in `instance/sources/`. Every option is explained in `docs/CONFIGURATION.md`; the excerpt here shows the most important ones. The file is validated with Pydantic on start and aborts with an understandable message on errors.

```yaml
site:
  name: "Let's Gau"
  base_url: "https://letsgau.de"        # domain not registered yet
  languages: [de, en]                   # first entry = default language
  owner: "<github-owner>"               # must match the repo owner, else build aborts
  contact_email: "hallo@letsgau.de"     # for source suggestions and feedback
  feedback_form_endpoint: ""            # form service URL; empty = mailto fallback
  timezone: "Europe/Berlin"             # decides what "today" is
  goatcounter: ""                       # optional cookieless visitor counts

region:
  label: "Schongau"
  municipalities:                       # name and/or postcode; districts are found automatically
    - { name: "Schongau", postcode: "86956" }
    - { name: "Altenstadt", postcode: "86972", separate: ["Schwabniederhofen"] }
    - { name: "Peiting", postcode: "86971", separate: ["Herzogsägmühle"] }
    - { name: "Hohenfurch", postcode: "86978" }

window:
  display_days: 21                      # how far ahead the website shows
  crawl_days: 28                        # how far ahead we search (1 week buffer)
  store_days: 180                       # events seen up to this far ahead are kept
  deep_check_days: 7                    # period that gets thorough re-checks

jobs:                                   # format: off | daily | weekly:mon,thu | monthly:1
  discovery: "monthly:1"
  events: "weekly:mon,thu"
  build: "daily"                        # rebuild daily so "today" is correct

models:
  discovery: "claude-sonnet-5-5"
  events: "claude-sonnet-5-5"
  merge: "claude-haiku-5-5"

ai:
  auth: "subscription"                  # subscription (Claude Code + plan) | api_key (Claude API)

limits:
  max_web_searches_per_run: 250         # cost brake per run and stage
  places_per_request: 6                 # places per Claude request
  max_runtime_minutes: 60

depth:                                  # thoroughness: focus passes, source sweeps, open search
  discovery_focus_passes: true
  crawl_sources_per_request: 4
  open_search: "alternate"

events:
  description_max_chars: 200

sources:
  whitelist_file: "instance/sources/whitelist.yaml"
  blacklist_file: "instance/sources/blacklist.yaml"
  flyers_file: "instance/sources/flyers.yaml"         # pages read as images/PDFs
  venues_file: "instance/sources/venues.yaml"         # venue -> place corrections
  instagram_file: "instance/sources/instagram.yaml"   # Instagram accounts
  instagram_candidates_file: "instance/sources/instagram_candidates.yaml"

instagram:
  posts_per_account: 10
  max_post_age_days: 21

excluded_topics:                        # topic blacklist: never include such events
  - "First-aid courses and similar mandatory courses"
  - "Events in strip clubs, swinger clubs and erotic events"
  - "Events by far-right parties and groups"
  # ... plus league matches, self-help groups, church services, members-only events

excluded_title_patterns:                # regexes on the German title, dropped without asking the AI
  - '\bJahreshauptversammlung\b'

tags:                                   # fixed list, the AI must not invent new ones
  - { id: concert,         de: "Konzert",            en: "Concert" }
  - { id: party,           de: "Party",              en: "Party" }
  - { id: sports,          de: "Sport",              en: "Sports" }
  - { id: art-culture,     de: "Kunst & Kultur",     en: "Art & Culture" }
  - { id: theatre-cinema,  de: "Theater & Kino",     en: "Theatre & Cinema" }
  - { id: outdoor,         de: "Outdoor",            en: "Outdoor" }
  - { id: family-kids,     de: "Familie & Kinder",   en: "Family & Kids" }
  - { id: market-festival, de: "Markt & Fest",       en: "Market & Festival" }
  - { id: food-drink,      de: "Kulinarik",          en: "Food & Drink" }
  - { id: talk-workshop,   de: "Vortrag & Workshop", en: "Talk & Workshop" }
  - { id: religion,        de: "Religion",           en: "Religion" }
  - { id: seniors,         de: "Senioren",           en: "Seniors" }
```

Whitelist and blacklist are simple lists:

```yaml
# sources/whitelist.yaml - always checked explicitly on every event run
- url: "https://www.schongau.de/veranstaltungen"
  note: "City of Schongau"

# sources/blacklist.yaml - never used as a source
- domain: "example-spam.de"
  reason: "outdated dates"
```

The URLs are examples. Instead of a domain, a blacklist entry can also be a single `url` (a page that is already read elsewhere); the site's own domain is on the blacklist too, so the site never reads itself as a source.

## Data model

The files in `data/` (on the `data` branch) are the whole state; every event is stored exactly once, even if it lasts several days or appears on several pages. Past events are deleted during the merge; the Git history is enough of a record. All fields and rules are in `docs/DATA_MODEL.md`.

| File | Content |
| --- | --- |
| `data/places.json` | places of the configured municipalities with coordinates, plus the fingerprint of the municipality list |
| `data/sources.json` | known sources with origin, status and hit statistics |
| `data/events.json` | all events from yesterday up to `store_days` into the future (searched up to `crawl_days`) |
| `data/pages.json`, `data/flyers.json`, `data/instagram.json` | what the AI has already read (page texts, flyers, posts) with the events found; Instagram accounts |
| `data/state.json` | last run per job, geo fingerprint, usage of the last run |
| `data/runs.json` | the latest runs per job: what each changed and dropped |
| `data/suggested.md`, `data/report.md` | source suggestions from discovery; diagnostics report for the operator |

**Event**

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

The example is made up and only shows the shape.

| Field | Rule |
| --- | --- |
| `id` | stable: start date + slug of title and place; does not change on merges |
| `parent_id` | set for programme items, e.g. a band at the medieval market; the place is inherited from the main event |
| `title`, `description` | always DE and EN; proper names stay unchanged; description at most 200 characters, in our own words |
| `schedule.start_time` | `null` if unknown; never guess |
| `schedule.dates` | list of single days when not continuous, e.g. only the Advent weekends |
| `schedule.opening_hours` | optional, per weekday; the website shows today's hours |
| `primary_tag` | exactly one, decides the grouping by category |
| `tags` | 1 to 3 from the fixed list, includes `primary_tag` |
| `status` | `scheduled`, `postponed` or `cancelled` |
| `kind` | `event` (one-off), `routine` (regular groups, training, lower-league matches) or `course` (with registration); offers (lunch menus, discounts, opening hours) are dropped |
| `sources` | all places it was found; exactly one is `primary`, preferably the organiser's page |

**Status life cycle**

```mermaid
stateDiagram-v2
  [*] --> scheduled: newly found
  scheduled --> cancelled: cancellation notice found
  scheduled --> postponed: new date found
  postponed --> [*]: old date passed
  cancelled --> [*]: date passed
  scheduled --> [*]: date passed
```

A cancelled event is not deleted but stays visible until its date. When an event is postponed, a new event is created on the new date, and `postponed_to` points to it.

**Source**

| Field | Rule |
| --- | --- |
| `url`, `domain` | entry page of the source |
| `kind` | `municipality`, `club`, `venue`, `calendar`, `press`, `other` |
| `places` | places the source is relevant for |
| `origin` | `whitelist`, `discovery` or `crawl` (found by chance during an event run) |
| `status` | `active`, `blacklisted` or `dormant` (several runs without an event; read again only after a pause); the blacklist file always wins |
| `hits`, `last_hit` | how many events came from here recently; basis for whitelist suggestions |
| `last_result`, `empty_runs` | what the last event run found there and how many runs in a row found no event |

## Jobs and AI pipeline

A workflow starts every day; the script decides from `config.yaml` and `state.json` which of the five stages are due, and otherwise exits after seconds. Every stage can also be started on its own from the CLI and with a button on GitHub.

**1. Scheduler**

- Cron in the workflow daily early in the morning, 02:00 UTC; also `workflow_dispatch` with the choice `auto`, `geo`, `discovery`, `events`, `build`, `all`. The button is also available in the GitHub app on the phone.
- A `concurrency` group in the workflow so two runs never overlap.
- Locally: `python -m letsgau run --job events --dry-run --limit-places 3`.

**2. Geo (only on change)**

- The area is a list of municipalities (`region.municipalities`, name and/or postcode) instead of a drive-time radius: a radius cut municipalities arbitrarily, a list of municipalities is unambiguous for visitors and organisers.
- Fingerprint = hash of the municipality list. If it differs from `state.json`, the places are recomputed and discovery is forced afterwards; without a change the stage does nothing.
- One Overpass query per municipality (OpenStreetMap, no key): via the postcode area or the municipal boundary. The result is the municipality and its districts; the event crawl groups by municipality. Districts in `separate` appear as places of their own.

**3. Discovery with Sonnet (default monthly)**

- Task: find well-maintained event sources for every municipality, i.e. municipal calendars, clubs, cultural centres, cinemas, cafés, sports halls, regional calendars and the press.
- Three passes per batch with fixed search lists: official and regional calendars, clubs and parishes, venues and annual festivals. Each pass also reports which categories it did not find.
- Rate every source: are there current dates? With date and place as text? How often is it updated?
- New sources go into `sources.json` with `origin: discovery` and are used by the event crawl from then on.
- Instagram accounts found, and candidates from `instagram_candidates.yaml`, are checked via their profile and only taken over if they belong to the municipality.
- The job also writes `data/suggested.md` to the `data` branch (ADR-004): sources with many hits as whitelist candidates, suspicious ones as blacklist candidates. Taking one over means copying a block into the respective YAML file.

**4. Event crawl with Sonnet (default Monday and Thursday)**

- Municipalities are split into batches of `places_per_request`; each batch gets several small, targeted calls instead of one big one (ADR-005).
- Page cache: the pipeline downloads every whitelist and known source itself as text. An unchanged page costs no AI call and its events from back then are reused; the AI reads changed pages without web access. Pages that cannot be read as text are read by an agent with web access.
- Flyer pages (`flyers.yaml`): posters and PDFs are downloaded and only read when they are new.
- Instagram (`instagram.yaml` and accounts linked on source pages): the latest posts of business and creator accounts via the Graph API; every post is read once.
- Week 1 (`deep_check_days`), thoroughly: re-check the source pages of known events for whether date, time and place are right and whether they say "cancelled" or "postponed".
- Open search (every second run): a fixed list of search queries per municipality with its postcode, worked through completely over several runs.
- The AI reports known events only by their ID (`known_seen`) and writes out new ones in full.
- Output: JSON in a fixed schema, then validation with Pydantic. Invalid entries are dropped and logged with a reason (`data/runs.json`, `data/report.md`).

Rules in the prompt:

- Only events with a concrete date and a place in the area; invent nothing, time `null` instead of guessing.
- Tags only from the list, exactly one `primary_tag`.
- Programme items of a bigger event (a band at the medieval market, a fire-eater, a children's choir) as children with `parent_id`, not as events of their own.
- Multi-day events once with start and end date, not per day.
- Title and description equally in DE and EN; description in our own words, no copied texts.
- Give every place it was found as a source, prefer the organiser's page as `primary`.

**Topic blacklist:** the entries of `excluded_topics` are in the prompt as free text; matching events are not output at all. To be safe, the merge step checks new and stored events once more against the list with Haiku and drops matches with a log entry. Clear cases (annual general meeting, church service, rehearsal) are caught by `excluded_title_patterns` without AI. Unlike the source blacklist, this works per event, independent of the website.

**5. Merge**

1. Deterministic matching: dates overlap, same place, similar normalised title. Clear matches are merged and their sources appended.
2. Unclear pairs are decided yes or no by Haiku, in the same call as the topic check, the classification (`kind`, main category) and the bundling of separately announced performances of one occasion under a main event.
3. Set the status: take over a cancellation or postponement from the crawl. An event that is not found again stays unchanged: the AI search does not find everything on every run, so a missing hit is no sign of a cancellation.
4. Delete events that ended before yesterday.

**6. Build and deploy**

- Jinja2 renders all pages into `site/` (see Website and AI readability). Runs daily so "today" is always right.
- The workflow commits `data/` (with `suggested.md`) to the `data` branch with the built-in `GITHUB_TOKEN` and publishes `site/` with the official Pages action.
- Every run writes a summary into the GitHub job overview: new, changed and cancelled events, number of searches, tokens and estimated cost.
- Run log: every discovery and event run (and every failed run) goes into `data/runs.json` (the latest 10 per job). From it come the public "Recent changes" page (new, cancelled and postponed events) and the diagnostics report `data/report.md` for the operator: errors, warnings, dropped entries with reason, merged duplicates, sources without hits, Instagram problems and what is waiting for review.

The prompts are separate files in `prompts/`, so they are versioned and can be adjusted without code changes.

## Website

The website is designed from the phone: one page per day, compact event rows, details only on tap. That way even 100 events on a Saturday can be skimmed in about a minute.

**Addresses**

| Page | Path |
| --- | --- |
| Start page | `/` redirects to the stored language, otherwise `/de/` |
| Today | `/de/` shows today |
| Day | `/de/2026-11-14/` and `/en/2026-11-14/` |
| Event | anchor on the day page, e.g. `/de/2026-11-14/#2026-11-14-boxabend-peiting` |
| Content pages | `/de/about/`, `/de/fehlt-mein-event/`, `/de/impressum/`, `/de/datenschutz/`, `/de/feedback/` |
| Recent changes | `/de/neu/`, `/en/new/`: new, cancelled and postponed events of the latest runs, linked in the footer next to "Last updated" (`noindex`) |
| Not found | `/404.html` forwards every missing address, such as a past day, instantly to the start page in the same language |

If the built start page is older than today, a small script jumps to the right day.

**Layout of a day page** (the German site; labels as shown to visitors)

```text
+------------------------------------+
| Let's Gau        [Suche]     DE|EN  |
| Events in Schongau, Altenstadt,    |   coverage note
| Peiting und Hohenfurch             |
| Über die Seite  Fehlt mein Event?  |
| [Heute] [Morgen]                   |
| Do 12 | Fr 13 | Sa 14 | So 15 | >  |   date bar, swipeable
|  18   |  41   |  97   |  63   |    |   number of events
| [Filter]                           |   opens categories and grouping
+------------------------------------+
| Samstag, 14. November 2026  97     |
| ganztägig Weihnachtsmarkt Schongau |   all-day first
| 14:00  Kinderflohmarkt   Peiting   |
| 19:00  Malabend          Café X    |
|        Malen mit Wein, ...         |   expanded
|        Quelle: cafe-x.de (+2)      |
| 20:00  Mittelaltermarkt  Altenstadt|
|        heute 5 Programmpunkte      |
+------------------------------------+
| Automatisch per KI gesammelt.      |
| Zuletzt aktualisiert · Letzte Änd. |
+------------------------------------+
```

The entries in the wireframe are placeholders.

**Making the coverage visible**

- Right below the site name, clearly readable, is what the site covers: "Events in Schongau, Altenstadt, Peiting und Hohenfurch", in English "Events in Schongau, Altenstadt, Peiting and Hohenfurch".
- The sentence is generated by the build from `region.municipalities`, so it is never wrong and fits forks automatically.
- The same sentence is in `llms.txt`, in the `meta description` and on the about page.

**Navigation**

- The site always opens on today; an outdated start page (built yesterday) jumps to the right day via script. Quick buttons Today and Tomorrow.
- A horizontally scrollable date bar with weekday, date and number of events; weekends are highlighted.
- Swiping left or right on the list changes the day; arrow links as a fallback without JavaScript.
- The header sticks to the top, shrinks to one line when scrolling down and reappears when scrolling up.

**Day list**

- One continuous list: all-day and multi-day events first, then by time.
- One row: time, title, venue and place, categories. A tap expands it: description, address, main source as a link plus "+2 more sources".
- A multi-day event that takes place every day (Christmas market, exhibition, festival weekend) shows "until 23.12." and today's opening hours if known. A series with gaps (weekly market, course, cinema screenings) shows no end date but the next dates ("More dates: Fri 20.11., Fri 27.11.").
- Main events with a programme: one row with "5 programme items today"; the programme appears only when expanded.
- Status: cancelled is struck through with a red note; postponed has a link to the new day.

**Filter, search, grouping**

- A filter button opens a panel with grouping and category chips with three states: neutral, include, exclude. Several includes = OR; exclude always wins. Active filters are shown as a row above the list.
- A programme item appears on its own only if a filter matches it but not its main event; then with "part of Medieval market".
- The search in the header searches all shown days (title, place, description, categories) through a search index that is only loaded when searching.
- "Group by": none (default, by time), category by `primary_tag`, place.
- Filter, grouping and language are stored in the browser (localStorage with try/catch) and are kept when paging through days.

**Technology and language**

- All events are in the HTML; JavaScript only shows and hides and loads nothing. Without JavaScript everything is visible, just without filters.
- One CSS file, one JS file without a framework (under 14 KB, plus the search), system fonts, no external CDNs or Google Fonts.
- The DE|EN switch jumps to the same day in the other language. Fixed texts are in `i18n/de.yaml` and `i18n/en.yaml`; event texts come bilingual from the pipeline.

## AI readability and SEO

An AI or Google should understand everything a person sees, without JavaScript. There are six building blocks for that, all generated by the build.

| Building block | Implementation |
| --- | --- |
| Finished HTML | all events in the markup, a fixed address per day and language, an anchor per event |
| schema.org `Event` | JSON-LD per event on the day page with `name`, `startDate`, `endDate`, `location`, `description`, `eventStatus` (Scheduled, Cancelled, Postponed); programme items via `superEvent` and `subEvent` |
| `llms.txt` | in the root: what the site is, region and municipalities, updates, tag list, address pattern of the day pages, links to JSON and ICS, note "AI-collected, no guarantee", time of the last update |
| Raw data | `/data/events.json` as a public copy and `/data/events.ics` to subscribe to |
| Crawler access | `robots.txt` allows all, explicitly including GPTBot, ClaudeBot, PerplexityBot and Google-Extended; `sitemap.xml` with the start pages, the day pages of the next 7 days and the content pages (day pages are gone after their day) |
| Metadata | `<title>` and `meta description` per day (e.g. "Was ist los in und um Schongau am Samstag, 14. November"), `hreflang` DE/EN, `canonical` (the start page is its own canonical, as the one permanent address), Open Graph tags for a nice preview when shared via WhatsApp |

Every page visibly shows "Last updated" with date and time, so people and AIs can judge how current it is, along with the last run of the event search, source search and places with ✓ or ⚠, and the link to "Recent changes".

## Content pages and legal

All content pages are Markdown files in `instance/content/`, one per language, and are built with the same layout. For forks they are templates with clearly marked placeholders.

**About** (`content/about.de.md`, `about.en.md`): Matthias writes the story behind the site himself. A template with placeholders for idea, motivation and contact.

**Why is my event not here?** (`content/missing-event.*.md`), written for café owners and clubs, without technical jargon:

1. The site collects automatically from public websites and from Instagram accounts it knows (business and creator accounts only), but not from Facebook.
2. Put the event on your own website or in a public calendar, such as the municipality's, with date, time and place as text and not only as an image.
3. Publish as early as possible. Timings stay deliberately vague ("regularly", "a few days before"), so the page does not become wrong when frequencies change.
4. Still missing: suggest the website by email to `contact_email`. After a check it goes on the whitelist and is checked on every run.

**Feedback** (`/de/feedback/`, `/en/feedback/`): one form for three concerns: event or source missing, report an error, and feature request.

- Fields: type (choice), message, optional email for questions, an invisible honeypot field against spam.
- The static site has no backend, so the form goes to a form service; its address is in `site.feedback_form_endpoint`. Pick a service hosted in the EU and name it in the privacy policy.
- If no endpoint is set, the page shows a `mailto:` link with a prefilled subject per concern instead.
- Next to it, links to the GitHub issue forms for everyone with a GitHub account.
- Link in the footer of every page and on "Why is my event not here?".

**Changelog**: not implemented; `CHANGELOG.md` is in the repo. For visitors there is the "Recent changes" page with the event changes of the latest runs instead.

**AI note** at the bottom of every day page and on the about page: events are collected automatically by AI and may be wrong or outdated. Please check briefly with the organiser or by web search before going.

**Legal** (not legal advice, have it checked before going live):

- Imprint with provider details under the German Digital Services Act (Digitale-Dienste-Gesetz).
- Privacy policy: GitHub Pages processes IP addresses on access; no cookies, no external fonts or CDNs; localStorage only for filters and language. Optionally GoatCounter counts page views (`site.goatcounter`): without cookies and without personal data, the only external script; the privacy policy then names it.
- Copyright: only our own short descriptions, no copied texts or images from the sources; the source is linked.

## Repository, documentation, secrets, costs

The repo visibly separates configuration, content, data, code and generated output, so people and AIs see right away what goes where.

**Language:** everything technical is English: code, comments, docstrings, commit messages, pull requests, issues, prompts, config keys and comments, tag IDs, file names, log output and all repo docs (`README.md`, `CLAUDE.md`, `docs/`, including this concept). German exists only in website content, i.e. `i18n/de.yaml` and `content/*.de.md`. This concept was first written in German and translated to English on Dec 5, 2026.

**One repo, the instance in its own folder**, so forks do not take over Matthias' configuration, data and imprint:

- One public repo `letsgau` (MIT). Code, templates, prompts and docs are in the root as usual; everything Schongau-specific is under `instance/`, i.e. `config.yaml`, `sources/` and `content/`.
- Generated data (`data/`, `geo/`) is committed by the bot to a separate `data` branch, never to `main`. That keeps the history of `main` clean, and a fork does not copy the data by default, because GitHub only copies `main`.
- `letsgau init` asks for region, municipalities, name, domain, contact and owner and replaces `instance/` with fresh files from `examples/instance/`.
- Protection in the build: it aborts if placeholders are still in place or `site.owner` does not match the GitHub owner of the repo (`GITHUB_REPOSITORY_OWNER`). A copied config with someone else's domain and imprint never goes live that way.
- The repo is under Matthias' personal GitHub account. Moving it to an organisation is possible at any time later; GitHub redirects old links.
- A split into an engine repo and an instance repo only once others seriously use the project.

```text
letsgau/                  branch main (public, MIT)
  README.md               what it is, how to set up your own region
  CLAUDE.md               guide for AI assistants
  CHANGELOG.md            Keep a Changelog, SemVer
  .env.example            template for local secrets
  docs/
    CONCEPT.md            this document
    ARCHITECTURE.md       Mermaid: context, container, sequence, state
    DATA_MODEL.md         fields and rules
    CONFIGURATION.md      every option explained
    OPERATIONS.md         run jobs, debug, check costs
    decisions/            short ADRs (ADR-001, ...)
  prompts/                discovery.md, events.md, merge.md, instagram_screen.md,
                          instagram_session.md
  instance/               Matthias' Schongau instance
    config.yaml           Schongau and neighbours, letsgau.de, owner
    sources/              whitelist, blacklist, flyers, venues, instagram,
                          instagram_candidates (.yaml)
    content/              about, missing-event, feedback, imprint, privacy (DE/EN)
  examples/instance/      templates for `letsgau init` (placeholders)
  i18n/                   de.yaml, en.yaml
  src/letsgau/            cli, init, scheduler, config, models, geo, discovery,
                          crawl, pages, flyers, instagram, merge, runlog,
                          ai_runner, build, feeds, util
  templates/              Jinja2: base, day, page, feedback, changes,
                          redirect, not_found, partials
  static/                 style.css, app.js, search.js, feedback.js, mail.js, icons
  tests/                  recorded AI responses, no AI calls
  .github/
    workflows/            ci.yml, run.yml, geo-check.yml, crawl-check.yml,
                          site-check.yml
    ISSUE_TEMPLATE/       bug, feature request, source suggestion
  site/                   generated, in .gitignore

branch data (bot only)
  data/                   places, sources, events, pages, flyers, instagram,
                          state, runs (.json), suggested.md, report.md
  geo/                    legacy (isochrone.geojson of the old drive-time area),
                          no longer written
```

**Documentation**

- `README.md` for people: what the project does, a screenshot, setup in five steps (fork, secrets, `config.yaml`, enable Pages, start the first run), manual start, connecting a domain.
- `docs/ARCHITECTURE.md` with the Mermaid diagrams from this concept, as C4 context, container, sequence and state diagrams.
- `CLAUDE.md` for AI assistants: file map, important commands, conventions, prohibitions. Prohibitions: never commit secrets, never change `site/` by hand, schema changes only with a migration of the JSON files, prompt changes with a `--dry-run` test run.
- Docstrings in every module and every option in `config.yaml` commented.

**Secrets**

- In GitHub under Settings, Secrets: `CLAUDE_CODE_OAUTH_TOKEN` (subscription mode) or `ANTHROPIC_API_KEY` (API mode), optionally `INSTAGRAM_ACCESS_TOKEN` and `INSTAGRAM_USER_ID`. They are stored encrypted, redacted in logs and not copied when forking. The name for the imprint is the repository variable `IMPRINT_NAME`, not in the public code.
- Commits and deploy use the built-in `GITHUB_TOKEN` with the permissions `contents: write`, `pages: write`, `id-token: write`.
- Locally: `.env` (in `.gitignore`) following the template `.env.example`.
- Set a monthly spending limit in the Anthropic Console.

In subscription mode `CLAUDE_CODE_OAUTH_TOKEN` replaces `ANTHROPIC_API_KEY`; the token is created locally with `claude setup-token`.

**Costs** (rough expectation, measure after the first runs)

| Item | Expectation |
| --- | --- |
| Claude API | No extra cost in subscription mode, but counts against the subscription's usage limits. In API mode probably single to low double digits in euros per month; web searches are billed per search on top |
| GitHub Actions and Pages | free for public repos |
| OpenStreetMap Overpass | free, no key, queries only when the area changes |
| Instagram Graph API | free, needs an Instagram professional account of your own |
| Domain | a few euros per year |

The job summary of every run shows tokens, searches and estimated cost, so the estimate is quickly replaced by real numbers.

## Implementation plan

Claude Code builds in nine phases, each as its own pull request with tests and updated docs. A phase is done when all its criteria are met.

> **Historical:** all nine phases are implemented; the criteria below show the original plan and are no longer ticked. Where they differ from the current state (drive time and centre in phase 1, `include_places`, `sources/suggested.md`), the description further up applies.

**Phase 0: Scaffold**

- [ ] Repo structure as above, `pyproject.toml`, Ruff, pytest, `ci.yml` runs green
- [ ] `config.yaml` is loaded with Pydantic; a typo gives a clear message with line and field
- [ ] `python -m letsgau --help` lists all commands; `README.md`, `CLAUDE.md` and `docs/ARCHITECTURE.md` as a first version

**Phase 1: Geo**

- [ ] For Schongau and 30 minutes, a plausible place list with drive times is created in `data/places.json`
- [ ] Changing the drive time or the centre triggers a recomputation, a second run without change does not
- [ ] `include_places` and `exclude_places` work, e.g. Landsberg and Weilheim

**Phase 2: Event crawl**

- [ ] A run returns events for 28 days, all pass the schema validation
- [ ] No source comes from a blacklisted domain; every whitelist source was checked
- [ ] Every event has DE and EN texts, tags only from the list, exactly one `primary_tag`
- [ ] `--dry-run` and `--limit-places` work

**Phase 3: Merge and status**

- [ ] Two runs in a row create no duplicates; sources are appended
- [ ] Test fixtures for cancellation, postponement, a vanished event and programme items give the right status or `parent_id`
- [ ] A multi-day event is in `events.json` once; past events are deleted

**Phase 4: Website**

- [ ] Day pages DE and EN for 21 days with coverage note, date bar, sections, expanding, programme items and status display
- [ ] Filter with include and exclude, search, grouping, swiping; settings are kept when paging
- [ ] A fixture day with 100 events is easy to scan on a 375 px wide screen
- [ ] Without JavaScript all events are visible; Lighthouse mobile at least 90 for performance and accessibility

**Phase 5: AI readability**

- [ ] JSON-LD passes the schema.org validator without errors
- [ ] `llms.txt`, `events.json`, `events.ics`, `sitemap.xml`, `robots.txt` are generated
- [ ] Fetching a day page with `curl` shows all events in the text

**Phase 6: Scheduler and workflow**

- [ ] The daily run executes only due jobs; a frequency change in `config.yaml` is respected on the next run
- [ ] The "Run workflow" button with job choice works
- [ ] Data is committed, Pages is deployed, the job summary shows changes and costs

**Phase 7: Discovery**

- [ ] A discovery run (Sonnet) adds to `sources.json` and writes `sources/suggested.md` with rated candidates
- [ ] It is triggered automatically after a geo change

**Phase 8: Content, domain, wrap-up**

- [ ] About, "Why is my event not here?", imprint, privacy policy as templates in DE and EN
- [ ] Custom domain described in `README.md`, `CNAME` is generated from `base_url`
- [ ] A fresh fork with a different centre, e.g. Murnau, runs through after `letsgau init` with only the README steps and contains no Schongau data

## Project organisation on GitHub

Tasks, bugs, wishes and changes are tracked entirely on GitHub, so code and to-dos are in one place and Claude Code can work with them directly.

- **Issues and milestones:** phase 0 creates a milestone per phase and an issue per acceptance criterion. Backlog ideas become issues with the label `backlog`.
- **Project board** (GitHub Projects) with the columns Todo, In progress, Done. A pull request with `Closes #12` closes the issue and moves it automatically.
- **Labels:** `phase-0` to `phase-8`, `bug`, `feature-request`, `source-suggestion`, `backlog`, `crawler-report`.
- **Issue forms** in `.github/ISSUE_TEMPLATE/` for bug, feature request and source suggestion; the same categories as in the feedback form.
- **Changelog:** `CHANGELOG.md` following Keep a Changelog, versions following SemVer, commits following Conventional Commits. Every pull request adds to the `Unreleased` section.
- **Releases:** every completed phase becomes a release with a tag (`v0.1.0`, `v0.2.0`, ...). Forks can update to such a tag on purpose.

## Backlog

Ideas for after version 1, not part of the phases.

- [ ] **Crawler report as a GitHub issue:** partly implemented as `data/report.md` on the `data` branch (without an issue or notification). Every run opens an issue "Crawler report YYYY-MM-DD" with the label `crawler-report`. Content: new, changed and cancelled events; failed fetches; dropped entries with reason (schema, topic blacklist); new sources as whitelist and blacklist candidates to tick off; searches, tokens and estimated cost. The previous run's report is closed automatically; notifications come through the GitHub app. Needs `issues: write` in the workflow and would replace `sources/suggested.md` in the long run.

## Open points

Matthias should decide these points before or during phase 0; each has a proposal that Claude Code starts with otherwise.

| Question | Proposal |
| --- | --- |
| Is `letsgau.de` available, does the name stay? | check with DENIC; until then the working name Let's Gau |
| Language of code and repo docs | decided: English, see the Repository section |
| Repo public or private? | public: Actions and Pages are free; Pages for private repos needs a paid GitHub plan |
| Licence | MIT |
| Landsberg and Weilheim included by default? | decided: no; the area is the municipality list in `region.municipalities` |
| Contact email for source suggestions | an address of its own on the domain |
| Imprint details | to be filled in by Matthias |
| Cost limit per run and per month | 150 searches per run, set a monthly limit in the Console after the first runs |
| Facebook and Instagram | Instagram implemented (Graph API, business and creator accounts); Facebook does not allow automated reading and stays out |
