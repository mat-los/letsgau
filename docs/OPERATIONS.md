# Operations

> How to run, check and debug the pipeline.

## Validate the configuration

```bash
python -m letsgau check
```

## Run jobs locally

```bash
python -m letsgau run --job events --dry-run --limit-places 3
```

`--job` accepts `auto` (only due jobs), `geo`, `discovery`, `events`, `build`
or `all`. `events` also runs `build` afterwards, so new events go live at once. `--dry-run` writes nothing to `data/`, `geo/` or `site/`.
`letsgau run` reads `.env` from the current directory (existing environment
variables win).

## Geo stage

```bash
python -m letsgau run --job geo --dry-run
```

```bash
python -m letsgau run --job geo
```

- Writes `data/places.json` and `data/state.json` (the bot commits them to the
  `data` branch).
- Looks up every municipality of `region.municipalities` in OpenStreetMap with
  one Overpass query each: by postcode area (`boundary=postal_code`) if a
  postcode is given, else by the municipality boundary (`admin_level=8`) with
  that name. The result is the municipality and its districts (towns, villages,
  hamlets, suburbs); the event crawl batches by municipality.
- A name without postcode that matches more than one municipality aborts with
  "add its postcode".
- Skips everything if the municipality list is unchanged; `--force` recomputes
  anyway. A changed list of municipalities sets `force_discovery` in
  `state.json`.
- Overpass queries take a few seconds to about 40 s each.

### Live check on GitHub

*Actions → Geo check → Run workflow* runs the geo stage as a dry run with the
instance config and prints the municipalities and their places in the job
summary. It also runs on pull requests that change the workflow file.

### External services

| Service | Default URL | Override |
| --- | --- | --- |
| Overpass API | `https://overpass-api.de/api/interpreter`, then `overpass.private.coffee`, then `maps.mail.ru` (first that answers; if all fail, the list is retried after 60 s and 120 s) | `OVERPASS_URL` (comma-separated list) |

Every request is logged to stderr with status and duration (`geo: POST ...`).
No API key is needed.

## Event crawl

```bash
python -m letsgau run --job events --dry-run --limit-places 3
```

- Needs `data/places.json` (run `--job geo` first) and the secret of the
  configured `ai.auth` mode.
- Prints every event and writes `data/events.json` and the usage to
  `data/state.json` (not with `--dry-run`). `--limit-places N` crawls only the
  first N municipalities (in the order of `region.municipalities`).
- Places are grouped by municipality (`municipality` in `places.json`); the
  prompt lists each municipality with its districts, and events keep the exact
  district as their place.
- With `depth.crawl_sources_per_request: N` (default 4) every whitelist and
  known source is first downloaded as text (`src/letsgau/pages.py`: visible
  text with detail links, up to 5 pages via "next" links, `robots.txt`
  respected):
  - unchanged since the last run (same SHA-256 in `data/pages.json`): the
    events read from it then are used again, no AI call;
  - changed: the text goes to a *page* call without web access (several pages
    per call, up to about 60,000 characters), and the result is cached;
  - not readable as text (download blocked, PDF, a calendar loaded by
    JavaScript, no dates in the text): the source stays with the agent sweep
    below, and text mode is tried again after 28 days.

  The log shows `pages: N unchanged (reused), N changed (read as text), N for
  the agent` per batch. Page, sweep and re-check calls get the known events of
  their sources with their ids; the AI lists those it finds again in
  `known_seen` (id, status, and date or time only if they changed) instead of
  writing them out again in two languages, and writes out only new events. Then every batch is split into *source sweeps* (only
  the agent sources), *re-checks* and the *open search*:
  - each sweep reads N known sources (whitelist first, then discovered ones)
    completely, following pagination to the end of the window, with at most 8
    searches to find moved pages;
  - each re-check call opens the sources of up to 20 known events of the next
    `deep_check_days` and reports date, time, cancellation or postponement.
    Events that a source call of the same run already reported again count as
    confirmed and are left out, and so are events whose source page was read
    as text in this run (found there, or no longer listed), and events whose
    primary source is an Instagram or Facebook
    post (a fetch gets no content there); if none remain, the re-check call is
    skipped;
  - the open search (every other run with `depth.open_search: alternate`, the
    default) skips the known sources and runs a fixed query checklist per
    municipality (every month of the window, 15 topics, every district), each
    query with the municipality's postcode from `region.municipalities`, so
    that places of the same name elsewhere do not crowd out the results.
    Its budget, `depth.crawl_searches_per_request`, is split into calls of
    about 13 searches (default 13 → one call), each with a part of the
    checklist. Every run starts the checklist at a different query (Monday
    and Thursday about half a list apart), so over a few runs every query is
    run even when a call stops early. The log lists the searches each call
    actually ran. A call that stops early is not asked again: a second
    attempt in a live run repeated the same queries and found nothing new.

  All answers go through the same merge, which
  removes duplicates between the calls. If a call fails, the events of the
  other calls are kept and the failure is listed as a warning. An event that is
  not found again keeps its status (a missing hit is no evidence that it was
  dropped). `0` gives one combined call per batch (cheaper, less complete).
- Flyer pages (`sources.flyers_file`) get one extra call each: the pipeline
  downloads up to `max_files` posters and PDFs (`src/letsgau/flyers.py`) and the
  model reads them without web access (Claude Code: Read on a temporary
  `files/` folder; API: attached as image/document blocks). An image costs
  about 1,500 input tokens. If nothing could be downloaded, no AI call is made
  and the crawl warns.
- Flyer cache (`data/flyers.json`): every downloaded file gets a SHA-256
  fingerprint. Only new or changed files are sent to the AI, which reports
  every event on them up to `store_days`; unchanged files reuse the stored
  events without an AI call. Identical files under two URLs are read once. The
  log shows `N flyer file(s) from <page>, N already read, N new`.
- Instagram (`sources.instagram_file`, `instagram.*`; `src/letsgau/instagram.py`):
  every batch ends with one Instagram step, so accounts found by its other
  calls are read in the same run.
  - **Accounts:** the accounts of the list whose `places` are in the batch,
    then (with `instagram.read_mined`) accounts *mined* in this or earlier
    runs: every web call reports the Instagram accounts that the pages it read
    link to (`instagram_accounts` in its answer), and new ones are added to
    `data/instagram.json` with the batch's municipalities; discovery adds
    accounts too (see *Discovery*). At most `max_accounts_per_run` accounts per
    run: the list first, then the mined accounts read least recently, so all
    of them take turns when there are more than the limit.
  - **Reading:** the Graph API's *Business Discovery* returns the latest
    `posts_per_account` posts (caption, image or video cover, carousel images,
    time, link). Posts older than `max_post_age_days` and posts already read
    are skipped; new posts are read by the AI in groups of 6 (caption plus up
    to 4 images each, no web access), with the post's link as the source.
    Results are cached per post, like flyers.
  - **Accounts that cannot be read:** personal and private accounts
    (`not_business`) or unknown names (`not_found`) are marked and tried again
    after 30 days; a warning only for accounts on the list. An invalid token,
    a rate limit or a network error stops the step for the run, with a
    warning. Without the two secrets the step is skipped with one warning.
  - The token is never written to logs, warnings or `data/instagram.json`.
- Events whose German title matches `excluded_title_patterns` (for example
  `Jahreshauptversammlung`, `Probe`) are dropped by the validation and
  removed from the stored events by the merge, without asking the AI.
- Warnings name dropped events with the reason (schema, window, place, tags,
  source), failed batches and whitelist sources that were not checked.
- Subscription mode runs `claude -p` (Claude Code CLI, `npm install -g
  @anthropic-ai/claude-code`) in a temporary directory with only WebSearch and
  WebFetch. `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are removed from its
  environment so it never bills an API key. Runs count against the plan's usage
  limits; the cost shown is what the run would cost at API prices (the CLI's
  `total_cost_usd`), a measure of how much of the plan a run uses.
- API mode needs `ANTHROPIC_API_KEY` and the Anthropic SDK (`pip install -e
  '.[api]'`; the Run workflow installs it when the secret is set); the cost shown is an estimate from token
  prices and $10 per 1,000 searches.
- `LETSGAU_RECORD_DIR=dir` saves every raw AI answer (for test fixtures).
- The merge runs in the same stage (also with `--dry-run`, which then only
  prints its summary): `merge: N new, N updated (N by similarity), N cancelled,
  N postponed, N excluded by topic, N past deleted, N retagged`.
  Unclear duplicates, the topic check of new events and the classification of
  new events, of stored events without a `kind` and of stored events with the
  primary tag `seniors` (kind, primary tag; a demoted `seniors` is dropped) cost
  one call to the merge model (Haiku) per run; if that call fails, unclear
  pairs stay separate and nothing is reclassified. Only the crawl model removes
  entries as offers or course series (`removed '…': not an event (offer)`,
  `removed '…': course over several sessions (course_series)`): it read the source,
  the merge model sees one line per event. Each unclear pair is logged with the
  model's answer (`tie-break N: 'A' / 'B' (date): same event|different`); a pair of two
  programme items of the same main event names that event in the prompt.
  The same call groups acts of one occasion: entries at the same named venue on the
  same day (e.g. a youth centre announcing each band of its anniversary in a post of
  its own) are shown to the model; for the ones it calls one occasion, the merge adds a
  main event with the model's title and description and makes the acts its programme
  items (`grouped … under …`, `N occasions grouped`). Such a main event has no source
  page of its own: it counts as found whenever one of its items is found again.
  A main event whose only item is on the same day with a nearly identical title (two
  sources of the occasion itself, not an act) is folded into one entry
  (`folded … into …: the same occasion`).
  After it, one line shows what the site lists in its display window:
  `crawl: shown in the next 21 days: N entries, event N (x %), routine N (x %),
  course N (x %); religion as primary tag N (x %); offers dropped in this run: N`.
  Before the merge, the venues file (`sources.venues_file`) is applied to the
  stored events: `crawl: venues: moved '…' from Schongau to Schwabniederhofen`.
  Merged without that call: a title similarity of at least 0.85 (words of the
  place and venue names and prefixes like "Film:" do not count), and pairs in
  the same slot (day, start time, municipality) that share a source page and
  have a title similarity of at least 0.5.
  Besides title similarity 0.5–0.85, every pair with the same day, start time
  and municipality goes to that call, also two events already stored (which
  are then combined: the older one stays, sources are joined, links to the
  removed one are redirected).

### Check the sources

```bash
python -m letsgau sources --check
```

Lists every whitelist URL (templates expanded for the municipalities in
`data/places.json`) with its HTTP status. The *Crawl check* workflow runs it for
the configured municipalities and shows the result in the job summary.

### Live check on GitHub

*Actions → Crawl check → Run workflow* (input: number of places, default 3)
computes the places for the instance config, runs discovery into a throwaway
`data/` and then the crawl as a dry run, with `CLAUDE_CODE_OAUTH_TOKEN`. Results appear only in the job summary and the
`crawl-recordings` artifact. It is manual only: a run uses about as much of the
plan as a real run (roughly $6 at API prices for one municipality with the
thorough `depth` settings), so use it for bigger prompt changes before merging;
for a small test area a real *Run* after merging is the cheaper test.

## Discovery

```bash
python -m letsgau run --job discovery --dry-run --limit-places 2
```

- Runs monthly (`jobs.discovery`) and after every geo change. Municipalities are
  batched by `depth.discovery_places_per_request`. With
  `depth.discovery_focus_passes` (default) each batch gets three calls to the
  discovery model (`models.discovery`, Sonnet by default), one per focus: official and regional calendars (and
  the municipality's club directory), clubs and parishes (working through that
  directory), venues, institutions and annual events. Each pass has a fixed
  German query checklist per municipality and sees the sources of the earlier
  passes. Without focus passes it is one general call per batch.
- Every focus pass also reports coverage per category (`found`,
  `nothing_found`, `not_checked`); the gaps are printed and listed in the
  *Coverage* section of `data/suggested.md`.
- Adds new sources to `data/sources.json` (`origin: discovery`), re-rates known
  ones, syncs the whitelist in and marks blacklisted domains.
- **Instagram** (with `sources.instagram_file`):
  - every pass reports the Instagram accounts it saw (`instagram_accounts`);
    the venues pass runs `site:instagram.com <town> …` searches on purpose,
    but the search tool ignores the `site:` operator, so they rarely find an
    account (the scheduled session below does that job);
  - the passes list the cafés, bars, pubs, clubs and venues they saw in
    `venues_seen`; the venues pass reads the municipality's own gastronomy
    and business directory for it;
  - the pipeline's own search rarely shows Instagram usernames, so a
    **scheduled Claude Code session**
    (`prompts/instagram_session.md`, monthly after discovery) searches the
    accounts of the venues in `data/instagram.json` (`venues`) with the web
    search of a Claude Code session and proposes them in
    `instance/sources/instagram_candidates.yaml` by pull request; after the
    merge, the next events or discovery run checks them;
  - **every** account found by discovery, every entry of
    `sources.instagram_candidates_file` and every mined account that was
    never read yet, is checked with the Graph API (`business_discovery` with
    name, biography and website; needs the `INSTAGRAM_*` secrets). It is kept
    only if it is a business or creator account whose name, biography or
    website names the municipality (or one of its districts), or whose
    username contains it together with more than the bare place name, or
    which links the organiser's own website. Others go to `rejected` in
    `data/instagram.json` (checked again after 180 days) and are removed
    from the accounts; at most 40 checks per run. Accounts on the list
    (`instagram.yaml`) are never checked. The log lists confirmed, rejected
    and known accounts that were checked and kept, with the evidence.
- Writes `data/suggested.md` on the `data` branch: whitelist candidates (≥ 3
  hits or rating ≥ 4) and blacklist candidates as YAML blocks to copy.
- The events stage gives each batch the active sources of its municipalities
  (rating ≥ 3 or ≥ 2 hits; all of them in sweep mode, at most 12 in combined
  mode) and counts hits per source after every run.
- Every events run stores what it found on each source it read (`last_result`
  in `sources.json`). A source without an event in 3 runs in a row, spanning at
  least 7 days (so manual runs close together do not count), becomes
  `dormant` and is left out of the sweeps until 28 days after its last sweep;
  then it is read once more, and an event makes it active again. Whitelist
  entries are never made dormant. The log shows `crawl: sources: N read, N with
  events; now dormant: …`.
- Known sources are only listed in the prompt (not opened or reported again)
  if they are whitelisted, or were rated or had a hit in the last 90 days
  (`RECHECK_SOURCES_DAYS`); older ones are listed separately to be re-rated.
- Usage: the run of 2026-11-13 for Schongau and Altenstadt (Sonnet, three
  passes, 20 searches each) made 3 calls with 24 searches, about $0.80 at API
  prices.

## Build the website

```bash
python -m letsgau run --job build
```

- Renders `site/` from `data/events.json` (and `data/places.json` for the
  grouping by place): `/<lang>/` (today) and `/<lang>/<YYYY-MM-DD>/` for
  `display_days` days in every language, plus `/` (language redirect).
  "Today" is the date in `site.timezone`. The start page is its own canonical
  (the one permanent address); a dated page is its own canonical too, so on
  its day the two show the same list under two canonicals.
- `/404.html`: GitHub Pages serves it for every missing path, e.g. a day page
  that has passed. It forwards at once to the start page in the language of
  the path (`/en/2026-11-28/` → `/en/`; other paths: the stored or default
  language, like `/`; without JavaScript the default language). It is
  `noindex`, and the HTTP status stays 404, so search engines drop old pages.
- `/de/neu/` and `/en/new/` ("Letzte Änderungen" / "Recent changes", linked
  next to "Zuletzt aktualisiert" in the footer, `noindex`, not in the sitemap):
  per events run of `data/runs.json` the new, cancelled and moved events, each
  linked to its next shown day. While fewer than 10 runs are logged, older days
  are filled in from the events' `first_seen` dates (new events only). It shows
  nothing internal: no sources, costs or dropped candidates (those are in
  `data/report.md`, see *Run log and report*).
- Links are relative, so the folder works on a custom domain and on
  `<owner>.github.io/<repo>/`; canonical and hreflang use `site.base_url`.
- Aborts if `config.yaml` still has placeholders or, in GitHub Actions,
  `site.owner` differs from the repository owner.
- `--dry-run` builds into a temporary folder instead of `site/`.
- Preview locally: `python -m http.server --directory site` and open
  `http://localhost:8000/de/`.

Content pages come from `instance/content/<page>.<lang>.md` (about,
missing-event, imprint, privacy, optional feedback intro); config values are
filled in, `[TODO: ...]` markers are listed by `letsgau check` and reported by
the build. The build also writes `/<lang>/feedback/` and `CNAME` for a custom
domain in `base_url`.

## Set up a new region

```bash
python -m letsgau init
```

Asks for region label, municipalities, site name, URL, contact and GitHub owner (or
takes `--label --municipalities --name --base-url --contact --owner --yes`) and
replaces `instance/` with fresh files from `examples/instance/`.

Machine-readable outputs (`src/letsgau/feeds.py`), all generated by the build:

| File | Content |
| --- | --- |
| day pages | schema.org `Event` per event as JSON-LD (`@graph`; `endDate` falls back to the start day), program items as `subEvent`/`superEvent`, `eventStatus` Scheduled/Cancelled/Postponed |
| `/llms.txt` | what the site is, coverage, URL patterns, data links, tags, AI notice, last update |
| `/data/events.json` | public copy of `data/events.json` |
| `/data/events.ics`, `/data/events.<lang>.ics` | iCalendar feed; times in UTC, events on single dates once per date |
| `/data/search.<lang>.json` | search index: every event of the displayed days once (on its first displayed day), sorted by date and time, with folded search text (including the category names in every language) and the status if not scheduled; fetched by `static/search.js` only when a search starts |
| `/sitemap.xml` | the start pages, the day pages of the next 7 days (from tomorrow; day pages are gone after their day, and today's list is the start page) and the content pages (about, missing event, privacy) with hreflang alternates; not the imprint and the feedback page, which always carry `noindex` |
| `/robots.txt` | allows everyone, explicitly GPTBot, ClaudeBot, PerplexityBot, Google-Extended; with `site.indexing: false` only `Allow: /` (every page then carries `noindex`) |

The *Site check* workflow builds the fixture day with 100 events and runs
Lighthouse (mobile; performance and accessibility must be ≥ 90) and a `curl`
check that every event is in the HTML.

## Run on GitHub

The workflow `.github/workflows/run.yml` runs daily at 02:00 UTC (03:00 Berlin time in winter, 04:00 in summer; GitHub may
start scheduled runs some minutes late) and can be
started by hand: *Actions → Run → Run workflow* (also in the GitHub mobile app),
with the job (`auto`, `geo`, `discovery`, `events`, `build`, `all`) and an
optional dry run. A `concurrency` group prevents overlapping runs. The deploy
job runs only when the run job uploaded a site, so a run that builds nothing
(e.g. `discovery`) is not marked as failed.

What `--job auto` does (`src/letsgau/scheduler.py`):

| Stage | When |
| --- | --- |
| `geo` | always; does nothing unless the municipalities changed |
| `discovery` | when its schedule is due, or forced after a geo change (`force_discovery`) |
| `events` | when its schedule is due |
| `build` | when its schedule is due (default daily) and after every events run |

"Due" means: the most recent scheduled day up to today is after the job's last
successful run (`last_run` in `state.json`). A missed run is caught up the next
day, and a changed frequency in `config.yaml` applies on the next run. A failing
stage does not stop the build; the run then ends with exit code 1.

The workflow checks out the `data` branch as a worktree (created on the first
run), links `data/` and `geo/` into the checkout, runs the pipeline, commits the
changes to `data` as `letsgau-bot` and deploys `site/` with the official Pages
actions. The job summary lists the stages, event changes (new, updated,
cancelled, postponed, excluded, deleted) and the AI usage.

### Run log and report

After every events and discovery run (and every failed geo, discovery or
events run) the scheduler adds an entry to `data/runs.json` (the latest 10
runs per job, see [DATA_MODEL.md](DATA_MODEL.md#run-log-dataruns-json)) and
rewrites **`data/report.md`** on the `data` branch, the operator's diagnostics
report (`src/letsgau/runlog.py`). Read it on GitHub (branch `data`,
`data/report.md`). It has these sections:

- **Needs attention**: failed runs, warnings of the latest events run
  (failed batches, whitelist sources a batch did not check), unreachable
  sources, a cost jump (the latest run cost more than twice the median of the
  earlier ones), an Instagram token that was refused, accounts that cannot be
  read, dormant sources.
- **Latest runs**: one line per run with result, duration, AI calls, searches,
  estimated cost and the changes (new, updated, cancelled, moved, past
  deleted, rejected, excluded; sources with events).
- **Latest events run in detail**: candidates dropped by the validation with
  the reason (outside the area, outside the window, schema, …), events removed
  by topic, title pattern or as offers, duplicates merged (check for wrong
  merges), warnings and the free-text notes of the AI (moved or unreachable
  pages).
- **Sources**: sources by status, unreachable ones, active sources without an
  event in 3+ runs in a row, dormant ones, Instagram accounts with errors.
- **Waiting for review**: whitelist suggestions in `suggested.md`, Instagram
  candidates not checked yet, and what the latest discovery run added, with
  the free-text notes of its AI calls (blocked sites, pages to check by hand).

It holds counts, titles, reasons and URLs only: no AI transcripts and no
secrets. A run log or report that cannot be written never fails the run.

Every run also uploads the artifact **ai-recordings** (kept 7 days): the raw
answer of every AI call and, in subscription mode, the transcript of each call
(`*.transcript.jsonl`, every search query and fetched page). The log prints the
search queries of each call as `… N searches: query | query | …`. Use it to see
why an event was missed.

The Claude Code CLI is pinned (`CLAUDE_CODE_VERSION` in `run.yml` and
`crawl-check.yml`), because the pipeline relies on its flags (`--json-schema`,
`--tools`, `--setting-sources`) and on its JSON output (`structured_output`,
`modelUsage`). To update it, set the new version in both workflows, run the
*Crawl check* workflow and merge only if it succeeds.

One-time setup: *Settings → Pages → Source: GitHub Actions*, and the secrets
below.

## Secrets

| Secret | Needed for |
| --- | --- |
| `CLAUDE_CODE_OAUTH_TOKEN` | `ai.auth: subscription` (create with `claude setup-token`); must not be combined with `ANTHROPIC_API_KEY` in the same environment |
| `ANTHROPIC_API_KEY` | `ai.auth: api_key` |
| `INSTAGRAM_ACCESS_TOKEN` | optional: reading Instagram accounts (see below); without it, Instagram is skipped |
| `INSTAGRAM_USER_ID` | optional: the ID of your own Instagram professional account |

## Repository variables

| Variable | Needed for |
| --- | --- |
| `IMPRINT_NAME` | the operator's name in the imprint (`{{ imprint_name }}` in `instance/content/imprint.*.md`). It is set under *Settings → Secrets and variables → Actions → Variables*, not in the repository, so the public code does not contain it. The imprint page carries `noindex`, so search engines do not show it. Without the variable the imprint keeps a `[TODO]` marker and the build warns. Locally: `LETSGAU_IMPRINT_NAME` |

Locally, put them into `.env` (see `.env.example`). In API mode, set a monthly
spend limit in the Anthropic Console.

### Instagram setup

Only business and creator accounts can be read, through your own Instagram
*professional* account (Graph API, "Instagram API with Facebook Login"):

1. Switch your Instagram account to a professional account and link it to a
   Facebook page (page settings → Linked accounts → Instagram).
2. On developers.facebook.com create an app (type *Business*) and add
   *Instagram → API setup with Facebook Login*.
3. Add the permissions `instagram_basic`, `instagram_manage_insights` (required for
   Business Discovery; without it the API answers error `#10`, "Application does
   not have permission"), `pages_show_list`, `pages_read_engagement` and
   `business_management` (needed when the page belongs to a business portfolio)
   to the app's use case, and to the *Facebook Login for Business* configuration
   if you use one. The `instagram_business_*` permissions belong to "Instagram
   API with Instagram Login" and do not work here. In the *Graph API Explorer*,
   generate a user token with them; `<page id>?fields=instagram_business_account`
   (page ID from Business settings → Pages) shows your Instagram user ID.
4. Test: `<user id>?fields=business_discovery.username(<account>){media.limit(3){caption,timestamp,permalink}}`
   should return the account's latest posts.
5. For the workflow, create a token that does not expire: Meta Business Suite →
   Business settings → System users → assign the app and the page → generate
   a token with the permissions above. (A user token from the Explorer expires
   after hours, an extended one after about 60 days.)
6. Save it as the secret `INSTAGRAM_ACCESS_TOKEN` and the user ID as
   `INSTAGRAM_USER_ID`. List accounts in `instance/sources/instagram.yaml`.

Meta changes this API now and then; if every account fails with `auth` or
`other`, check the token and the current Meta documentation first. A missing
app permission (`permission`) stops the Instagram step for the whole run.

## Costs

Every run writes requests, searches, tokens, the estimated cost and the AI time
to the GitHub job summary; the usage of the last events and discovery runs is
also in `data/state.json` (`last_usage`), and of the latest 10 runs per job in
`data/runs.json` (the *Latest runs* table of `data/report.md`).

For reference, the events run of 2026-11-13 for two municipalities, before the
page cache: 22 AI calls, 1.96 M input and 234 k output tokens, about $2 at API
prices. Since then an unchanged source page costs no call, and known events are
answered by id; compare the job summaries of later runs with these numbers.
