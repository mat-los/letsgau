"""Event crawl stage (default model: Sonnet).

1. Load the places (``data/places.json``), whitelist, blacklist and the known
   events (``data/events.json``).
2. Group the places by municipality (``Place.municipality``: Herzogsägmühle and
   Birkland are searched together with Peiting) and split the municipalities
   into batches of ``limits.places_per_request``; each batch gets the
   whitelist sources assigned to its places (entries without ``places`` go to
   the first batch) and its known events in short form.
3. AI calls per batch (``prompts/events.md``, JSON schema from
   :func:`answer_schema`), planned by :func:`plan_calls`: with
   ``depth.crawl_sources_per_request`` > 0, *source sweeps* that each read a few
   known sources (whitelist, then discovered ones) completely, then one *open
   search* with a query checklist (:func:`search_queries`); with 0, one
   combined call. In sweep mode every source is first downloaded as text
   (:mod:`letsgau.pages`): unchanged pages reuse the events read from them
   before, changed pages go to *page* calls without web access, and only pages
   that cannot be read as text are swept by the agent. Every page on the flyer
   list (``sources.flyers_file``) gets its own call: :mod:`letsgau.flyers`
   downloads its posters/PDFs and the model reads them without web access. The
   blacklist is passed as blocked domains and hard filtered afterwards. The
   search budget ``limits.max_web_searches_per_run`` is spread over the calls;
   ``limits.max_runtime_minutes`` stops starting new calls.
4. Every candidate is validated (:func:`to_event`): dates in the crawl window,
   place in the area, tags from the list, exactly one primary tag and source,
   no blacklisted source. Invalid entries are dropped and logged.
5. The events are handed to :mod:`letsgau.merge`, which writes
   ``data/events.json``; usage goes to ``data/state.json``.
"""

from __future__ import annotations

import os
import re
import sys
import time
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from letsgau import flyers, instagram, merge, pages
from letsgau.ai_runner import FILES_DIR, AiError, AiRequest, Runner, make_runner
from letsgau.config import Config
from letsgau.models import (
    Event,
    EventKind,
    EventsFile,
    EventSource,
    EventStatus,
    FlyerCacheFile,
    InstagramFile,
    LocalizedText,
    PageCacheEntry,
    PagesFile,
    Place,
    PlacesFile,
    Schedule,
    State,
    Usage,
    Venue,
)
from letsgau.util import (
    DATA_DIR,
    PROMPTS_DIR,
    UMLAUTS,
    domain_of,
    is_blocked,
    load_json,
    logger,
    prompt_env,
    write_json,
)

PROMPT_FILE = "events.md"
MIN_SEARCHES_PER_BATCH = 3
MAX_SEARCHES_PER_BATCH = 40


class CrawlError(Exception):
    """Missing inputs (places, source lists) or no usable result at all."""


# --- source lists -------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


MUNICIPALITY_SLUG = "{municipality_slug}"


class WhitelistEntry(_Strict):
    url: str = Field(pattern=r"^https?://\S+$")
    note: str = ""
    places: list[str] = []
    """Places the source covers; empty = regional, checked in the first batch.

    A URL containing ``{municipality_slug}`` is a template: it is expanded once per
    municipality (restricted to ``places`` if given), e.g. ``.../{municipality_slug}/``
    becomes ``.../hohenpeissenberg/``.
    """

    @property
    def is_template(self) -> bool:
        return MUNICIPALITY_SLUG in self.url

    def expand(self, municipalities: Sequence[str]) -> list[WhitelistEntry]:
        """Concrete entries, one per municipality (only for templates)."""
        if not self.is_template:
            return [self]
        wanted = {p.casefold() for p in self.places}
        return [
            self.model_copy(
                update={
                    "url": self.url.replace(MUNICIPALITY_SLUG, slugify(name, 80)),
                    "places": [name],
                }
            )
            for name in municipalities
            if not wanted or name.casefold() in wanted
        ]


def expand_whitelist(
    whitelist: Sequence[WhitelistEntry], municipalities: Sequence[str]
) -> list[WhitelistEntry]:
    return [e for entry in whitelist for e in entry.expand(municipalities)]


class FlyerEntry(WhitelistEntry):
    """A page whose programme is in images or PDFs (``instance/sources/flyers.yaml``)."""

    max_files: int = Field(default=15, ge=1, le=40)
    """Images/PDFs downloaded from the page per run (in page order)."""


class InstagramEntry(_Strict):
    """An Instagram account read on every run (``instance/sources/instagram.yaml``)."""

    username: str
    places: list[str] = []
    """Places of the account (decides the batch); without, the first batch."""
    note: str = ""

    @field_validator("username")
    @classmethod
    def _handle(cls, value: str) -> str:
        handle = instagram.normalize(value)
        if handle is None:
            raise ValueError(f"not an Instagram account name: {value!r}")
        return handle


class BlacklistEntry(_Strict):
    """``domain``: never used as a source, also blocked for the AI's web access.
    ``url``: this page (and the pages below it) is not read as a known source, for
    example a second front end of an event database that is already read elsewhere."""

    domain: str | None = Field(default=None, pattern=r"^[a-z0-9.-]+\.[a-z]{2,}$")
    url: str | None = Field(default=None, pattern=r"^https?://\S+$")
    reason: str = ""

    @model_validator(mode="after")
    def _one_kind(self) -> BlacklistEntry:
        if (self.domain is None) == (self.url is None):
            raise ValueError("give either domain or url")
        return self


class VenueEntry(_Strict):
    """A venue and the place it is in (``sources.venues_file``); ``place: null`` = outside the
    area. Matched on the venue name, ignoring case, spaces and punctuation; the entry's name
    may be a part of the event's venue name ("Gasthof Janser" matches "Gasthof Janser,
    Schwabniederhofen")."""

    name: str = Field(min_length=4)
    place: str | None
    note: str = ""


def load_venues(config: Config) -> list[VenueEntry]:
    path = config.sources.venues_file
    return _load_list(Path(path), VenueEntry) if path and Path(path).exists() else []


def _load_list[T: (WhitelistEntry, FlyerEntry, BlacklistEntry, InstagramEntry, VenueEntry)](
    path: Path, model: type[T]
) -> list[T]:
    if not path.exists():
        raise CrawlError(f"{path} not found")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    if not isinstance(data, list):
        raise CrawlError(f"{path}: expected a list")
    try:
        return [model.model_validate(item) for item in data]
    except ValidationError as exc:
        raise CrawlError(f"{path}: {exc}") from exc


# --- ids and names --------------------------------------------------------------------


def slugify(text: str, max_len: int = 50) -> str:
    """ASCII slug: ``Schongauer Weihnachtsmarkt`` -> ``schongauer-weihnachtsmarkt``."""
    text = unicodedata.normalize("NFKD", text.translate(UMLAUTS))
    text = text.encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rsplit("-", 1)[0]
    return slug or "event"


def event_id(start: date, title: str, place: str) -> str:
    """Stable id: start date + slug of title and place (place only once)."""
    title_slug, place_slug = slugify(title), slugify(place, 30)
    parts = [start.isoformat(), title_slug]
    if place_slug not in title_slug:
        parts.append(place_slug)
    return "-".join(parts)


class PlaceIndex:
    """Maps place names from the AI to canonical names in ``places.json``, and known venues
    (``sources.venues_file``) to the place they are in."""

    def __init__(self, places: Sequence[Place], venues: Sequence[VenueEntry] = ()) -> None:
        self.names = {p.name.casefold(): p.name for p in places}
        # Municipality names are valid places too (e.g. Fuchstal has no place node).
        for place in places:
            if place.municipality:
                self.names.setdefault(place.municipality.casefold(), place.municipality)
        self.venues: list[tuple[str, str | None]] = []
        """(venue key, canonical place or None for outside the area), longest key first."""
        self.warnings: list[str] = []
        for entry in venues:
            place = self.resolve(entry.place) if entry.place else None
            if entry.place and place is None:
                self.warnings.append(
                    f"venues: place {entry.place!r} of {entry.name!r} is not in the area; ignored"
                )
                continue
            self.venues.append((merge.venue_key(entry.name), place))
        self.venues.sort(key=lambda v: -len(v[0]))

    def venue(self, name: str | None) -> tuple[bool, str | None]:
        """``(True, place)`` for a known venue (place ``None``: outside the area), else
        ``(False, None)``."""
        key = merge.venue_key(name)
        for known, place in self.venues if key else ():
            if known and known in key:
                return True, place
        return False, None

    def resolve(self, name: str | None) -> str | None:
        if not name:
            return None
        key = name.strip().casefold()
        if key in self.names:
            return self.names[key]
        # "Landsberg" -> "Landsberg am Lech", "Peiting (Obb.)" -> "Peiting"
        for known, canonical in self.names.items():
            if known.startswith(key + " ") or key.startswith(known + " "):
                return canonical
        return None


def relocate(events: Iterable[Event], index: PlaceIndex) -> tuple[list[Event], list[str]]:
    """Apply the venues file to stored events: a known venue moves its events to its place,
    and drops them if it is outside the area. Returns the events and a log line per change."""
    kept: list[Event] = []
    changes: list[str] = []
    for event in events:
        known, place = index.venue(event.venue.name)
        if known and place is None:
            changes.append(f"removed {event.title.de!r}: venue {event.venue.name!r} is outside")
            continue
        if known and place != event.venue.place:
            changes.append(f"moved {event.title.de!r} from {event.venue.place} to {place}")
            event = event.model_copy(
                update={"venue": event.venue.model_copy(update={"place": place})}
            )
        kept.append(event)
    return kept, changes


# --- AI answer ----------------------------------------------------------------------


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def _obj(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def answer_schema(tag_ids: Sequence[str], files: Sequence[str] = ()) -> dict[str, Any]:
    """JSON schema of one batch answer (strict: every field required, nulls allowed).

    With ``files`` (flyer and page calls) every event also names the file it is printed on.
    ``known_seen`` lists known events found again, by id, with only what changed.
    """
    text = _obj({"de": {"type": "string"}, "en": {"type": "string"}})
    day = {"type": "string", "format": "date"}
    tag = {"type": "string", "enum": list(tag_ids)}
    event = _obj(
        {
            "ref": {"type": "string"},
            "parent_ref": _nullable({"type": "string"}),
            "title": text,
            "description": text,
            "venue": _obj(
                {
                    "name": _nullable({"type": "string"}),
                    "place": {"type": "string"},
                    "address": _nullable({"type": "string"}),
                }
            ),
            "schedule": _obj(
                {
                    "start_date": day,
                    "end_date": _nullable(day),
                    "start_time": _nullable({"type": "string"}),
                    "end_time": _nullable({"type": "string"}),
                    "all_day": {"type": "boolean"},
                    "dates": _nullable({"type": "array", "items": day}),
                    "opening_hours": _nullable(
                        {
                            "type": "array",
                            "items": _obj(
                                {
                                    "days": {"type": "string"},
                                    "from": {"type": "string"},
                                    "to": {"type": "string"},
                                }
                            ),
                        }
                    ),
                }
            ),
            "primary_tag": tag,
            "tags": {"type": "array", "items": tag},
            "status": {"type": "string", "enum": ["scheduled", "cancelled", "postponed"]},
            "kind": {"type": "string", "enum": ["event", "routine", "course", "offer"]},
            "postponed_to_date": _nullable(day),
            "sources": {
                "type": "array",
                "items": _obj({"url": {"type": "string"}, "primary": {"type": "boolean"}}),
            },
            **({"file": {"type": "string", "enum": list(files)}} if files else {}),
        }
    )
    checked = _obj(
        {
            "url": {"type": "string"},
            "result": {"type": "string", "enum": ["events_found", "no_events", "unreachable"]},
        }
    )
    seen = _obj(
        {
            "id": {"type": "string"},
            "status": {"type": "string", "enum": ["scheduled", "cancelled"]},
            "start_date": _nullable(day),
            "start_time": _nullable({"type": "string"}),
            "source_url": _nullable({"type": "string"}),
            "kind": {"type": "string", "enum": ["event", "routine", "course", "offer"]},
            "parent_ref": _nullable({"type": "string"}),
            **({"file": {"type": "string", "enum": list(files)}} if files else {}),
        }
    )
    return _obj(
        {
            "events": {"type": "array", "items": event},
            "known_seen": {"type": "array", "items": seen},
            "checked_sources": {"type": "array", "items": checked},
            "instagram_accounts": {"type": "array", "items": {"type": "string"}},
            "notes": {"type": "string"},
        }
    )


class CandidateSource(BaseModel):
    url: str
    primary: bool = False


class Candidate(BaseModel):
    """One event as returned by the AI, before validation against the config."""

    ref: str
    parent_ref: str | None = None
    title: LocalizedText
    description: LocalizedText
    venue: Venue
    schedule: Schedule
    primary_tag: str
    tags: list[str]
    status: EventStatus = EventStatus.SCHEDULED
    kind: Literal["event", "routine", "course", "offer"] | None = None
    """``None`` in answers cached before the field existed."""
    postponed_to_date: date | None = None
    sources: list[CandidateSource] = []


# --- validation ---------------------------------------------------------------------


@dataclass
class Rejected:
    title: str
    reason: str


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(",.;:- ")
    return cut + "…"


def to_event(
    candidate: Candidate,
    *,
    config: Config,
    places: PlaceIndex,
    blocked: Sequence[str],
    today: date,
    parent: Event | None = None,
) -> Event:
    """Validate a candidate against the config and turn it into an :class:`Event`.

    Raises ``ValueError`` with the reason if the candidate must be dropped.
    """
    store_end = today + timedelta(days=config.window.store_days)
    pattern = config.excluded_title(candidate.title.de)
    if pattern is not None:
        raise ValueError(f"excluded title pattern {pattern!r}")
    if candidate.kind == "offer":
        raise ValueError("not an event (offer)")
    schedule = candidate.schedule
    if schedule.last_date < today:
        raise ValueError(f"already over ({schedule.last_date})")
    if schedule.start_date > store_end:
        raise ValueError(f"starts after store_days ({schedule.start_date})")

    known_venue, place = places.venue(candidate.venue.name)
    if known_venue and place is None:
        raise ValueError(f"venue {candidate.venue.name!r} is outside the area (venues file)")
    if place is None:
        place = places.resolve(candidate.venue.place)
    if place is None and parent is not None:
        place = parent.venue.place
    if place is None:
        raise ValueError(f"place {candidate.venue.place!r} is not in the area")

    allowed = set(config.tag_ids)
    unknown = [t for t in [candidate.primary_tag, *candidate.tags] if t not in allowed]
    if unknown:
        raise ValueError(f"unknown tags {unknown}")
    tags = list(dict.fromkeys([candidate.primary_tag, *candidate.tags]))
    if len(tags) > 3:
        raise ValueError(f"more than 3 tags {tags}")

    urls: list[CandidateSource] = []
    for source in candidate.sources:
        url = source.url.strip()
        if not url.startswith(("http://", "https://")) or is_blocked(url, blocked):
            continue
        if all(u.url != url for u in urls):
            urls.append(CandidateSource(url=url, primary=source.primary))
    if not urls:
        raise ValueError("no valid source (missing or blacklisted)")
    primary_index = next((i for i, u in enumerate(urls) if u.primary), 0)

    limit = config.events.description_max_chars
    description = LocalizedText(
        de=_truncate(candidate.description.de, limit),
        en=_truncate(candidate.description.en, limit),
    )
    venue = candidate.venue.model_copy(update={"place": place})
    return Event(
        id=event_id(schedule.start_date, candidate.title.de, place),
        parent_id=parent.id if parent else None,
        title=candidate.title,
        description=description,
        venue=venue,
        schedule=schedule,
        primary_tag=candidate.primary_tag,
        tags=tags,
        status=candidate.status,
        kind=EventKind(candidate.kind) if candidate.kind else None,
        sources=[
            EventSource(url=u.url, primary=i == primary_index, first_seen=today, last_seen=today)
            for i, u in enumerate(urls)
        ],
        first_seen=today,
        last_verified=today,
    )


def main_events(known: Iterable[Event], today: date, until: date) -> list[Event]:
    """Known multi-day events (a Christmas market, a festival week) between ``today`` and
    ``until``: the crawl may make an act it finds on another source ("Kinderchor auf dem
    Weihnachtsmarkt" in a music school's calendar) a programme item of one (``parent_ref``)."""
    return [
        e
        for e in known
        if e.parent_id is None
        and (e.schedule.dates or e.schedule.last_date != e.schedule.start_date)
        and e.kind in (None, EventKind.EVENT)
        and e.status is EventStatus.SCHEDULED
        and e.schedule.start_date <= until
        and e.schedule.last_date >= today
    ]


def _fits_main(schedule: Schedule, place: str | None, main: Event) -> bool:
    """A known main event fits an act if it is a multi-day main event and the act is on one of
    its days and in its place (or names no place)."""
    days = merge.all_days(main.schedule)
    if len(days) < 2 or main.parent_id is not None:
        return False
    if schedule.start_date not in days or schedule.last_date not in days:
        return False
    return place is None or place == main.venue.place


def _known_parent(cand: Candidate, main: Event, places: PlaceIndex) -> bool:
    return _fits_main(cand.schedule, places.resolve(cand.venue.place), main)


def events_from_answer(
    data: dict[str, Any],
    *,
    config: Config,
    places: PlaceIndex,
    blocked: Sequence[str],
    today: date,
    mains: Mapping[str, Event] | None = None,
) -> tuple[list[Event], list[Rejected]]:
    """Validate all candidates of one answer; parents are resolved before children. A
    ``parent_ref`` may also name a known main event (``mains``, see :func:`main_events`); it is
    kept only if the act fits that event's days and place."""
    raw = data.get("events") or []
    candidates: list[Candidate] = []
    rejected: list[Rejected] = []
    for item in raw:
        try:
            candidates.append(Candidate.model_validate(item))
        except ValidationError as exc:
            title = (item.get("title") or {}).get("de", "?") if isinstance(item, dict) else "?"
            first = exc.errors()[0]
            loc = ".".join(str(p) for p in first["loc"])
            rejected.append(Rejected(str(title), f"schema: {loc}: {first['msg']}"))

    by_ref: dict[str, Event] = {}
    events: list[Event] = []
    postponed: dict[str, str] = {}  # event id -> id of the same event at its new date
    # Parents first, so children can inherit the place and get the parent id.
    ordered = sorted(candidates, key=lambda c: c.parent_ref is not None)
    for cand in ordered:
        parent = by_ref.get(cand.parent_ref) if cand.parent_ref else None
        known_main = (mains or {}).get(cand.parent_ref or "") if parent is None else None
        if known_main is not None and _known_parent(cand, known_main, places):
            parent = known_main
            if not cand.venue.name:  # "Weihnachtsmarkt Schongau (Auftritt …)": the market's venue
                cand = cand.model_copy(update={"venue": known_main.venue})
        try:
            event = to_event(
                cand, config=config, places=places, blocked=blocked, today=today, parent=parent
            )
        except (ValueError, ValidationError) as exc:
            rejected.append(Rejected(cand.title.de, str(exc).splitlines()[0]))
            continue
        by_ref[cand.ref] = event
        events.append(event)
        if cand.status is EventStatus.POSTPONED and cand.postponed_to_date:
            new_id = event_id(cand.postponed_to_date, cand.title.de, event.venue.place)
            postponed[event.id] = new_id

    ids = {e.id for e in events}
    events = [
        e.model_copy(update={"postponed_to": postponed[e.id]}) if postponed.get(e.id) in ids else e
        for e in events
    ]
    return events, rejected


def seen_events(
    items: Iterable[Any],
    known: Mapping[str, Event],
    *,
    config: Config,
    blocked: Sequence[str],
    today: date,
) -> tuple[list[Event], list[Rejected]]:
    """Known events the AI found again (``known_seen``: id plus what changed), as events with
    the stored id, texts and tags, so the merge updates them without a full answer. A
    ``parent_ref`` naming a known multi-day event the act fits (see :func:`_fits_main`) makes
    a stored standalone act its programme item.

    A known event whose title matches ``excluded_title_patterns`` is rejected: the merge
    removes it from storage, and a copy from here would add it again."""
    store_end = today + timedelta(days=config.window.store_days)
    found: list[Event] = []
    rejected: list[Rejected] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        event = known.get(str(item.get("id") or ""))
        if event is None:
            rejected.append(Rejected(str(item.get("id")), "known_seen: unknown id"))
            continue
        pattern = config.excluded_title(event.title.de)
        if pattern is not None:
            reason = f"known_seen: excluded title pattern {pattern!r}"
            rejected.append(Rejected(event.title.de, reason))
            continue
        s = event.schedule
        update: dict[str, Any] = {}
        if not s.dates and s.last_date == s.start_date:  # only single days move
            if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(item.get("start_time") or "")):
                update["start_time"] = item["start_time"]
            try:
                day = date.fromisoformat(str(item.get("start_date") or ""))
            except ValueError:
                day = None
            if day is not None and today <= day <= store_end:
                overnight = s.end_date is not None and s.end_date > s.start_date
                end = day + timedelta(days=1) if overnight else None
                update |= {"start_date": day, "end_date": end}
        status = event.status
        if item.get("status") == "cancelled":
            status = EventStatus.CANCELLED
        url = str(item.get("source_url") or "").strip()
        if not url.startswith(("http://", "https://")) or is_blocked(url, blocked):
            url = next(src.url for src in event.sources if src.primary)
        kind = item.get("kind")
        link: dict[str, Any] = {}
        main = known.get(str(item.get("parent_ref") or ""))
        schedule = s.model_copy(update=update)
        if (
            event.parent_id is None
            and main is not None
            and main.id != event.id
            and _fits_main(schedule, event.venue.place, main)
        ):
            # an act stored as an event of its own, now linked to its known main event
            link = {"parent_id": main.id}
            if not event.venue.name:
                link["venue"] = main.venue
        found.append(
            event.model_copy(
                update={
                    **link,
                    "schedule": schedule,
                    "status": status,
                    "kind": EventKind(kind) if kind in EventKind._value2member_map_ else event.kind,
                    "sources": [
                        EventSource(url=url, primary=True, first_seen=today, last_seen=today)
                    ],
                    "last_verified": today,
                }
            )
        )
    return found, rejected


def known_for(call: CrawlCall, batch: Batch) -> list[Event]:
    """Known events of the batch listed on the sources of a ``pages`` or ``sources`` call."""
    if call.mode == "pages":
        urls = [t.url for t in call.pages]
    elif call.mode == "sources":
        urls = [w.url for w in call.whitelist] + [s.url for s in call.sources]
    else:
        return []
    return [e for e in batch.known if any(_same_source(u, s.url) for u in urls for s in e.sources)]


# --- batches and prompt ---------------------------------------------------------------


@dataclass
class PlaceGroup:
    """A municipality with the places (districts) that belong to it."""

    name: str
    places: list[Place]

    @property
    def drive_time_minutes(self) -> float | None:
        times = [p.drive_time_minutes for p in self.places if p.drive_time_minutes is not None]
        return min(times) if times else None

    @property
    def districts(self) -> list[str]:
        """Place names other than the municipality itself."""
        return [p.name for p in self.places if p.name != self.name]


def group_places(places: Sequence[Place]) -> list[PlaceGroup]:
    """Group places by municipality, in the order of the place list (the config order)."""
    groups: dict[str, PlaceGroup] = {}
    for place in places:
        name = place.municipality or place.name
        groups.setdefault(name, PlaceGroup(name=name, places=[])).places.append(place)
    return list(groups.values())


@dataclass
class Batch:
    number: int
    groups: list[PlaceGroup]
    whitelist: list[WhitelistEntry] = field(default_factory=list)
    known: list[Event] = field(default_factory=list)
    sources: list[Any] = field(default_factory=list)
    """Known, well-rated sources of the batch's municipalities (from discovery)."""
    flyers: list[FlyerEntry] = field(default_factory=list)
    """Pages whose images/PDFs are downloaded and read (``flyers.yaml``)."""

    @property
    def places(self) -> list[Place]:
        return [p for g in self.groups for p in g.places]


def make_batches(
    groups: Sequence[PlaceGroup],
    size: int,
    whitelist: Sequence[WhitelistEntry],
    known: Sequence[Event],
    flyers: Sequence[FlyerEntry] = (),
) -> list[Batch]:
    """Batches of ``size`` municipalities with their whitelist/flyer sources and known events."""
    batches = [
        Batch(number=i // size + 1, groups=list(groups[i : i + size]))
        for i in range(0, len(groups), size)
    ]
    if not batches:
        return []
    index = {p.name.casefold(): b for b in batches for p in b.places}
    index.update({g.name.casefold(): b for b in batches for g in b.groups})
    municipalities = [g.name for b in batches for g in b.groups]
    for entry in expand_whitelist(whitelist, municipalities):
        target = next(
            (index[n.casefold()] for n in entry.places if n.casefold() in index), batches[0]
        )
        target.whitelist.append(entry)
    for flyer in (e for entry in flyers for e in entry.expand(municipalities)):
        target = next(
            (index[n.casefold()] for n in flyer.places if n.casefold() in index), batches[0]
        )
        target.flyers.append(flyer)  # type: ignore[arg-type]
    for event in known:
        batch = index.get(event.venue.place.casefold())
        if batch is not None:
            batch.known.append(event)
    return batches


MONTHS_DE = (
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
)  # fmt: skip
SEARCH_TOPICS = (
    "Konzert",
    "Party",
    "Markt",
    "Theater OR Kabarett",
    "Kino",
    "Ausstellung",
    "Vortrag OR Lesung",
    "Führung",
    "Kinder Familie",
    "Heimspiel OR Turnier",
    "Pfarrei Kirche",
    "Verein Fest",
    "Advent OR Weihnachten",
    "Jugendzentrum OR Juze",
    "Livemusik OR Band live",
)
SWEEP_MAX_SEARCHES = 8
"""Searches for a source-sweep or re-check call (only to find moved pages)."""
SEARCHES_PER_SEARCH_CALL = 13
"""Target searches per open-search call: the open-search budget of a batch
(``depth.crawl_searches_per_request``) is split into calls of about this size, each with a
part of the checklist; one long call with the whole checklist stopped after a few searches."""
RECHECK_PER_CALL = 20
"""Known events per re-check call."""
PAGE_CHARS_PER_CALL = 60_000
"""Characters of source text per ``pages`` call (several changed pages share one call)."""


def search_queries(
    groups: Sequence[PlaceGroup],
    today: date,
    window_end: date,
    postcodes: Mapping[str, str] | None = None,
) -> list[tuple[str, list[str]]]:
    """The fixed query checklist of the open-search call, per municipality. A municipality's
    ``postcodes`` entry is added to its queries, so that places of the same name elsewhere
    (Altenstadt in Hesse) do not crowd out the results."""
    months: list[str] = []
    day = today.replace(day=1)
    while day <= window_end:
        months.append(f"{MONTHS_DE[day.month - 1]} {day.year}")
        day = (day + timedelta(days=32)).replace(day=1)
    plan = []
    for group in groups:
        m = group.name
        queries = [f"{m} Veranstaltungen", f"{m} Veranstaltungskalender"]
        queries += [f"{m} Veranstaltungen {month}" for month in months]
        queries += [f"{m} {topic}" for topic in SEARCH_TOPICS]
        queries += [f"{d} Veranstaltungen" for d in group.districts]
        code = (postcodes or {}).get(m.casefold(), "")
        plan.append((m, [f"{q} {code}" if code else q for q in queries]))
    return plan


@dataclass
class CrawlCall:
    """One AI call of a batch: a combined call, a sweep over known sources, or the open search."""

    mode: str  # "all" | "pages" | "sources" | "flyers" | "instagram" | "recheck" | "search"
    whitelist: list[WhitelistEntry] = field(default_factory=list)
    sources: list[Any] = field(default_factory=list)
    flyer: FlyerEntry | None = None
    """The page of a ``flyers`` call."""
    events: list[Event] = field(default_factory=list)
    """Known events of a ``recheck`` call."""
    queries: list[tuple[str, list[str]]] = field(default_factory=list)
    """Checklist part of a ``search`` call: (municipality, queries)."""
    pages: list[pages.PageText] = field(default_factory=list)
    """Downloaded source texts of a ``pages`` call."""


def run_number(today: date) -> int:
    """Counts the half weeks (Monday to Wednesday, Thursday to Sunday), so that two runs a week
    alternate; a dry run on the same day gets the same number."""
    return today.isocalendar().week * 2 + (1 if today.weekday() >= 3 else 0)


def open_search_due(setting: str, today: date) -> bool:
    """Whether this run includes the open search (``depth.open_search``)."""
    return setting == "every_run" or (setting == "alternate" and run_number(today) % 2 == 0)


def rotate_queries(
    queries: Sequence[tuple[str, list[str]]], today: date
) -> list[tuple[str, list[str]]]:
    """The checklist starting at a different query in every run.

    A search call usually runs only part of its checklist, so a fixed order would always
    skip the same queries. Two runs a week (Monday and Thursday) start about half a list
    apart, and over a few runs every query gets its turn. The order depends only on the
    date, so a dry run on the same day plans the same queries.
    """
    flat = [(m, q) for m, items in queries for q in items]
    if not flat:
        return []
    start = run_number(today) * ((len(flat) + 1) // 2) % len(flat)
    rotated: list[tuple[str, list[str]]] = []
    for m, q in flat[start:] + flat[:start]:
        if rotated and rotated[-1][0] == m:
            rotated[-1][1].append(q)
        else:
            rotated.append((m, [q]))
    return rotated


def split_queries(
    queries: Sequence[tuple[str, list[str]]], parts: int
) -> list[list[tuple[str, list[str]]]]:
    """Cut the checklist into ``parts`` parts of nearly equal size, keeping the grouping."""
    flat = [(m, q) for m, items in queries for q in items]
    parts = max(1, min(parts, len(flat)))
    result: list[list[tuple[str, list[str]]]] = []
    for i in range(parts):
        part: list[tuple[str, list[str]]] = []
        for m, q in flat[len(flat) * i // parts : len(flat) * (i + 1) // parts]:
            if part and part[-1][0] == m:
                part[-1][1].append(q)
            else:
                part.append((m, [q]))
        result.append(part)
    return result


def plan_calls(
    batch: Batch,
    sources_per_request: int,
    *,
    queries: Sequence[tuple[str, list[str]]] = (),
    recheck: Sequence[Event] = (),
    search_calls: int = 1,
    instagram: bool = False,
    sweep: Sequence[Any] | None = None,
    texts: Sequence[pages.PageText] = (),
) -> list[CrawlCall]:
    """Split a batch into source sweeps (``sources_per_request`` sources each), one call per
    flyer page, re-check calls for the known events of the deep-check window
    (:data:`RECHECK_PER_CALL` each) and open-search calls with a part of the checklist
    (``search_calls`` calls, see :data:`SEARCHES_PER_SEARCH_CALL`).

    With ``sources_per_request == 0`` the batch is one combined call (``mode="all"``) plus
    the flyer calls. The Instagram step (``instagram``) comes last.

    ``texts`` are changed source pages read as text: they come first, in ``pages`` calls of
    up to :data:`PAGE_CHARS_PER_CALL` characters. ``sweep`` are the sources the agent reads
    (default: all of the batch's whitelist and known sources).
    """
    flyer_calls = [CrawlCall("flyers", flyer=f) for f in batch.flyers]
    # last, so that accounts mined by every other call of the batch are read in the same run
    instagram_calls = [CrawlCall("instagram")] if instagram else []
    if sources_per_request <= 0:
        return [
            CrawlCall("all", list(batch.whitelist), list(batch.sources)),
            *flyer_calls,
            *instagram_calls,
        ]
    items: list[Any] = [*batch.whitelist, *batch.sources] if sweep is None else list(sweep)
    calls = []
    for text in texts:
        size = sum(len(t.text) for t in calls[-1].pages) if calls else 0
        if not calls or size + len(text.text) > PAGE_CHARS_PER_CALL:
            calls.append(CrawlCall("pages"))
        calls[-1].pages.append(text)
    for start in range(0, len(items), sources_per_request):
        chunk = items[start : start + sources_per_request]
        calls.append(
            CrawlCall(
                "sources",
                whitelist=[i for i in chunk if isinstance(i, WhitelistEntry)],
                sources=[i for i in chunk if not isinstance(i, WhitelistEntry)],
            )
        )
    calls += flyer_calls
    recheck = list(recheck)
    for start in range(0, len(recheck), RECHECK_PER_CALL):
        calls.append(CrawlCall("recheck", events=recheck[start : start + RECHECK_PER_CALL]))
    if search_calls > 0:
        parts = split_queries(queries, search_calls)
        calls += [CrawlCall("search", queries=p) for p in parts] or [CrawlCall("search")]
    return calls + instagram_calls


def confirmed(known: Event, found: Mapping[str, Event], municipality_of: Mapping[str, str]) -> bool:
    """True if an event found in this run is the known event (same id, or the same
    match the merge would make)."""
    if known.id in found:
        return True
    return any(
        merge.candidate_score(event, known, municipality_of) >= merge.CLEAR
        for event in found.values()
    )


def render_prompt(
    config: Config,
    batch: Batch,
    *,
    today: date,
    blocked: Sequence[str],
    max_searches: int,
    prompts_dir: Path = PROMPTS_DIR,
    call: CrawlCall | None = None,
    files: Sequence[Any] = (),
    posts: Sequence[Any] = (),
    mine_instagram: bool = False,
) -> str:
    env = prompt_env(prompts_dir)
    template = env.get_template(PROMPT_FILE)
    deep_end = today + timedelta(days=config.window.deep_check_days)
    window_end = today + timedelta(days=config.window.crawl_days)
    call = call or CrawlCall("all", list(batch.whitelist), list(batch.sources))
    return template.render(
        mode=call.mode,
        region=config.region,
        groups=batch.groups,
        today=today,
        window_end=window_end,
        store_end=today + timedelta(days=config.window.store_days),
        deep_check_end=deep_end,
        whitelist=call.whitelist,
        deep_check_events=(
            call.events
            if call.mode == "recheck"
            else [e for e in batch.known if e.schedule.start_date <= deep_end]
            if call.mode == "all"
            else []
        ),
        later_events=[e for e in batch.known if deep_end < e.schedule.start_date <= window_end],
        known_events=known_for(call, batch),
        main_events=main_events(batch.known, today, window_end),
        sources=call.sources,
        covered_sources=[w.url for w in batch.whitelist]
        + [s.url for s in batch.sources]
        + [f.url for f in batch.flyers],
        flyer=call.flyer,
        pages=[(f"page {i}", t.url, t.text) for i, t in enumerate(call.pages, 1)],
        files=[(f"{FILES_DIR}/{f.path.name}", f.url, f.kind) for f in files],
        posts=posts,
        mine_instagram=mine_instagram,
        queries=call.queries
        or search_queries(
            batch.groups,
            today,
            window_end,
            {m.name.casefold(): m.postcode for m in config.region.municipalities if m.name},
        ),
        tags=config.tags,
        excluded_topics=config.excluded_topics,
        blocked_domains=blocked,
        max_searches=max_searches,
        description_max_chars=config.events.description_max_chars,
    )


# --- stage ----------------------------------------------------------------------------


@dataclass
class BatchReport:
    number: int
    places: list[str]
    """Municipalities of the batch."""
    events: int = 0
    rejected: list[Rejected] = field(default_factory=list)
    whitelist_missing: list[str] = field(default_factory=list)
    notes: str = ""
    """Free-text remarks of the AI (moved sources, unreachable pages, ...)."""
    error: str | None = None
    usage: Usage = field(default_factory=Usage)
    calls: int = 0
    """AI calls of the batch that returned an answer."""
    last_usage: Usage = field(default_factory=Usage)
    """Usage of the most recent flyer call (added to the run total by the caller)."""


@dataclass
class CrawlResult:
    events: list[Event]
    batches: list[BatchReport]
    usage: Usage
    warnings: list[str]
    skipped_places: list[str] = field(default_factory=list)
    """Municipalities left out by ``--limit-places``."""
    municipality_of: dict[str, str] = field(default_factory=dict)
    """Place name -> municipality, for matching in the merge."""
    merge: merge.MergeReport | None = None
    """What the merge did (set by :func:`run`)."""
    flyer_cache: FlyerCacheFile | None = None
    """Updated flyer cache (written by :func:`run` unless it is a dry run)."""
    instagram_cache: InstagramFile | None = None
    """Updated Instagram accounts and posts (written by :func:`run` unless a dry run)."""
    page_cache: PagesFile | None = None
    """Updated page cache (written by :func:`run` unless it is a dry run)."""
    swept: dict[str, str] = field(default_factory=dict)
    """Source URL -> ``events`` | ``empty`` | ``unreachable`` for every whitelist and known
    source a successful call of this run read (see :func:`discovery.record_sweeps`)."""
    index: PlaceIndex | None = None
    """Places and venues of this run (the merge applies the venues file to stored events)."""
    before: list[Event] = field(default_factory=list)
    """Stored events before the merge (set by :func:`run`; titles for the run log)."""
    stored: list[Event] = field(default_factory=list)
    """Stored events after the merge (set by :func:`run`; titles for the run log)."""


def _same_source(url: str, checked: str) -> bool:
    a, b = urlsplit(url), urlsplit(checked)
    path_a, path_b = a.path.rstrip("/"), b.path.rstrip("/")
    return domain_of(url) == domain_of(checked) and (
        path_b.startswith(path_a) or path_a.startswith(path_b)
    )


def crawl(
    config: Config,
    runner: Runner,
    *,
    data_dir: Path = DATA_DIR,
    limit_places: int | None = None,
    today: date | None = None,
    prompts_dir: Path = PROMPTS_DIR,
    clock: Any = time.monotonic,
    fetch: flyers.Fetch | None = None,
    graph_get: instagram.Get | None = None,
    env: Mapping[str, str] | None = None,
) -> CrawlResult:
    """Run the AI over all batches and return validated events (writes nothing)."""
    today = today or date.today()
    places_file = load_json(data_dir / "places.json", PlacesFile, CrawlError)
    if places_file is None or not places_file.places:
        raise CrawlError("data/places.json is missing or empty; run `letsgau run --job geo` first")
    whitelist = _load_list(Path(config.sources.whitelist_file), WhitelistEntry)
    blacklist = _load_list(Path(config.sources.blacklist_file), BlacklistEntry)
    blocked = sorted({e.domain for e in blacklist if e.domain})
    existing = load_json(data_dir / "events.json", EventsFile, CrawlError)
    index = PlaceIndex(places_file.places, load_venues(config))
    stored, _ = relocate(existing.events if existing else [], index)
    known = [e for e in stored if e.parent_id is None]

    groups = group_places(places_file.places)
    skipped: list[str] = []
    if limit_places is not None:
        skipped = [g.name for g in groups[limit_places:]]
        groups = groups[:limit_places]
    flyer_list = flyers.load_flyers(config)
    batches = make_batches(groups, config.limits.places_per_request, whitelist, known, flyer_list)
    from letsgau import discovery  # late import: discovery imports this module

    sources_file = discovery.load_sources(data_dir)
    sweeps = config.depth.crawl_sources_per_request
    for batch in batches:
        batch.sources = discovery.known_sources_for(
            sources_file,
            [g.name for g in batch.groups],
            [w.url for w in batch.whitelist],
            limit=None if sweeps else discovery.MAX_KNOWN_PER_BATCH,
            skip_prefixes=[e.url for e in blacklist if e.url],
            today=today,
        )

    budget = config.limits.max_web_searches_per_run
    deadline = clock() + config.limits.max_runtime_minutes * 60
    usage = Usage()
    events: dict[str, Event] = {}
    reports: list[BatchReport] = []
    warnings: list[str] = list(index.warnings)
    if config.sources.venues_file and not Path(config.sources.venues_file).exists():
        warnings.append(f"{config.sources.venues_file} not found; no venue corrections")
    if config.sources.flyers_file and not Path(config.sources.flyers_file).exists():
        warnings.append(f"{config.sources.flyers_file} not found; no flyer pages are read")
    fetch = fetch or flyers.http_fetch
    robots = flyers.Robots(fetch)
    flyer_cache = load_json(data_dir / "flyers.json", FlyerCacheFile, CrawlError) or FlyerCacheFile(
        updated_at=datetime.now(UTC).replace(microsecond=0)
    )
    insta_on = bool(config.sources.instagram_file)
    insta_entries = instagram.load_instagram(config)
    if insta_on and not Path(config.sources.instagram_file).exists():
        warnings.append(f"{config.sources.instagram_file} not found; only mined accounts are read")
    insta_cache = load_json(
        data_dir / "instagram.json", InstagramFile, CrawlError
    ) or InstagramFile(updated_at=datetime.now(UTC).replace(microsecond=0))
    insta_state: dict[str, Any] = {"read": 0, "stop": False, "warned": False}

    deep_end = today + timedelta(days=config.window.deep_check_days)
    window_end = today + timedelta(days=config.window.crawl_days)
    municipality_of = {p.name: p.municipality or p.name for p in places_file.places}
    if insta_on and config.sources.instagram_candidates_file:
        instagram.check_listed_candidates(
            config,
            insta_cache,
            index=index,
            municipality_of=municipality_of,
            today=today,
            env=os.environ if env is None else env,
            get=graph_get or instagram.http_get,
            warnings=warnings,
        )
    by_batch: dict[int, BatchReport] = {}

    def report_of(batch: Batch) -> BatchReport:
        if batch.number not in by_batch:
            by_batch[batch.number] = BatchReport(batch.number, [g.name for g in batch.groups])
            reports.append(by_batch[batch.number])
        return by_batch[batch.number]

    page_cache = load_json(data_dir / "pages.json", PagesFile, CrawlError) or PagesFile(
        updated_at=datetime.now(UTC).replace(microsecond=0)
    )
    checked_by_batch: dict[int, list[str]] = {}
    read_sources: set[str] = set()  # source URLs read by a call that answered, or from text
    text_read: set[str] = set()  # source pages read as text in this run
    to_sweep: dict[int, list[Any]] = {}
    changed: dict[int, list[pages.PageText]] = {}
    for batch in batches:
        report_of(batch)  # every batch gets a report, also one without any AI call
        if not sweeps:
            continue
        to_sweep[batch.number], changed[batch.number] = [], []
        for item in [*batch.whitelist, *batch.sources]:
            entry = page_cache.pages.get(item.url)
            if pages.needs_agent(entry, today):
                page_cache.pages[item.url] = entry.model_copy(update={"last_seen": today})
                to_sweep[batch.number].append(item)
                continue
            try:
                text = pages.read(item.url, fetch, robots)
            except pages.PageError as exc:
                page_cache.pages[item.url] = PageCacheEntry(
                    mode="agent",
                    reason=str(exc),
                    version=pages.PAGE_CACHE_VERSION,
                    first_seen=entry.first_seen if entry else today,
                    last_seen=today,
                    last_changed=today,
                )
                to_sweep[batch.number].append(item)
                continue
            if entry is not None and pages.unchanged(entry, text):
                page_cache.pages[item.url] = entry.model_copy(update={"last_seen": today})
                _add_items(
                    entry.events,
                    report_of(batch),
                    events,
                    config=config,
                    index=index,
                    blocked=blocked,
                    today=today,
                    seen=entry.seen,
                    known={e.id: e for e in batch.known},
                )
                text_read.add(item.url)
                read_sources.add(item.url)
                checked_by_batch.setdefault(batch.number, []).append(item.url)
            else:
                changed[batch.number].append(text)
        reused = len(batch.whitelist) + len(batch.sources) - len(to_sweep[batch.number])
        reused -= len(changed[batch.number])
        _log(
            f"batch {batch.number}: pages: {reused} unchanged (reused), "
            f"{len(changed[batch.number])} changed (read as text), "
            f"{len(to_sweep[batch.number])} for the agent"
        )
    postcodes = {m.name.casefold(): m.postcode for m in config.region.municipalities if m.name}
    if sweeps and not open_search_due(config.depth.open_search, today):
        _log(f"open search: not in this run (depth.open_search: {config.depth.open_search})")
    plan = [
        (batch, call)
        for batch in batches
        for call in plan_calls(
            batch,
            sweeps,
            queries=rotate_queries(
                search_queries(batch.groups, today, window_end, postcodes), today
            ),
            recheck=[
                e
                for e in batch.known
                if e.schedule.start_date <= deep_end and not _from_social_post(e)
            ],
            search_calls=max(
                1, round(config.depth.crawl_searches_per_request / SEARCHES_PER_SEARCH_CALL)
            )
            if open_search_due(config.depth.open_search, today)
            else 0,
            instagram=insta_on,
            sweep=to_sweep.get(batch.number),
            texts=changed.get(batch.number, ()),
        )
    ]
    unreachable: set[str] = set()  # URLs a call reported as unreachable
    for position, (batch, call) in enumerate(plan):
        report = report_of(batch)
        several = sweeps > 0
        same_mode = [c for b, c in plan if b is batch and c.mode == call.mode]
        number = sum(1 for b, c in plan[: position + 1] if b is batch and c.mode == call.mode)
        tag = call.mode
        if call.mode in ("sources", "pages") or (len(same_mode) > 1 and call.mode != "flyers"):
            tag = f"{call.mode} {number}"
        prefix = f"[{tag}] " if several else ""
        remaining = budget - usage.web_searches
        if clock() > deadline:
            _skip(report, prefix + "skipped: max_runtime_minutes reached")
            continue
        if call.mode == "recheck":
            # the source calls of this run read the same pages: an event they reported
            # again is confirmed, only the others need a look at their own source
            # an event whose source page was read as text in this run is either among the
            # events found there or no longer on it: no AI call needed either way
            open_events = [
                e
                for e in call.events
                if not confirmed(e, events, municipality_of)
                and not any(_same_source(p, s.url) for p in text_read for s in e.sources)
            ]
            if not open_events:
                _log(
                    f"batch {batch.number}: {prefix}skipped, all {len(call.events)} events "
                    "confirmed by the source reading"
                )
                continue
            if len(open_events) < len(call.events):
                _log(
                    f"batch {batch.number}: {prefix}{len(call.events) - len(open_events)} of "
                    f"{len(call.events)} events confirmed by the source reading"
                )
            call = replace(call, events=open_events)
        if call.mode == "pages":
            done = _run_pages_call(
                config,
                runner,
                batch,
                call,
                report,
                events,
                today=today,
                blocked=blocked,
                prompts_dir=prompts_dir,
                index=index,
                step=f"events batch {batch.number}/{len(batches)} ({tag})",
                prefix=prefix,
                cache=page_cache,
            )
            usage = usage.add(report.last_usage)
            text_read.update(done)
            read_sources.update(done)
            checked_by_batch.setdefault(batch.number, []).extend(done)
            continue
        if call.mode == "flyers":
            flyers.run_flyer_call(
                config,
                runner,
                batch,
                call,
                report,
                events,
                today=today,
                blocked=blocked,
                prompts_dir=prompts_dir,
                index=index,
                fetch=fetch,
                robots=robots,
                warnings=warnings,
                step=f"events batch {batch.number}/{len(batches)} (flyers {call.flyer.url})",
                cache=flyer_cache,
            )
            usage = usage.add(report.last_usage)
            continue
        if call.mode == "instagram":
            instagram.run_instagram_call(
                config,
                runner,
                batch,
                report,
                events,
                today=today,
                blocked=blocked,
                prompts_dir=prompts_dir,
                index=index,
                fetch=fetch,
                warnings=warnings,
                step=f"events batch {batch.number}/{len(batches)} (instagram)",
                cache=insta_cache,
                entries=insta_entries,
                state=insta_state,
                env=os.environ if env is None else env,
                get=graph_get or instagram.http_get,
            )
            usage = usage.add(report.last_usage)
            continue
        if remaining < MIN_SEARCHES_PER_BATCH:
            _skip(report, prefix + "skipped: max_web_searches_per_run used up")
            continue
        if call.mode in ("sources", "recheck"):
            cap = SWEEP_MAX_SEARCHES
        elif call.mode == "search":
            # the open-search budget of a batch is spread over its search calls
            cap = max(
                MIN_SEARCHES_PER_BATCH,
                -(-config.depth.crawl_searches_per_request // len(same_mode)),
            )
        else:
            cap = config.depth.crawl_searches_per_request
        cap = min(cap, MAX_SEARCHES_PER_BATCH) if not several else cap
        per_call = min(cap, max(MIN_SEARCHES_PER_BATCH, remaining // (len(plan) - position)))
        prompt = render_prompt(
            config,
            batch,
            today=today,
            blocked=blocked,
            max_searches=per_call,
            prompts_dir=prompts_dir,
            call=call,
            mine_instagram=insta_on,
        )
        step = f"events batch {batch.number}/{len(batches)}"
        request = AiRequest(
            step=step + (f" ({tag})" if several else ""),
            model=config.models.events,
            prompt=prompt,
            schema=answer_schema(config.tag_ids),
            blocked_domains=blocked,
            max_searches=per_call,
        )
        try:
            result = runner.run(request)
        except AiError as exc:
            _skip(report, prefix + str(exc))
            _log(f"batch {batch.number}: {prefix}{exc}")
            continue
        report.calls += 1
        report.usage = report.usage.add(result.usage)
        note = str(result.data.get("notes") or "").strip()
        if note:
            report.notes = "\n".join(filter(None, [report.notes, prefix + note]))
        usage = usage.add(result.usage)
        found, rejected = events_from_answer(
            result.data,
            config=config,
            places=index,
            blocked=blocked,
            today=today,
            mains={e.id: e for e in batch.known},
        )
        again, unknown = seen_events(
            result.data.get("known_seen") or [],
            {e.id: e for e in batch.known},
            config=config,
            blocked=blocked,
            today=today,
        )
        found += again
        rejected += unknown
        report.rejected += rejected
        for event in found:
            if event.id in events:
                events[event.id] = merge.combine(events[event.id], event)
            else:
                events[event.id] = event
        report.events += len(found)
        if insta_on:
            mined = instagram.mine_instagram(result.data, batch, insta_cache, today)
            if mined:
                _log(f"batch {batch.number}: {prefix}Instagram accounts found: {', '.join(mined)}")
        checked = checked_by_batch.setdefault(batch.number, [])
        checked += [c.get("url", "") for c in result.data.get("checked_sources") or []]
        checked += result.fetched_urls
        if call.mode in ("sources", "all"):
            read_sources.update(w.url for w in call.whitelist)
            read_sources.update(s.url for s in call.sources)
        unreachable.update(
            str(c.get("url", ""))
            for c in result.data.get("checked_sources") or []
            if c.get("result") == "unreachable"
        )
        for title_reason in rejected:
            _log(f"batch {batch.number}: dropped {title_reason.title!r}: {title_reason.reason}")

    for batch, report in zip(batches, reports, strict=True):
        if report.calls:
            checked = checked_by_batch.get(batch.number, [])
            report.whitelist_missing = [
                w.url for w in batch.whitelist if not any(_same_source(w.url, c) for c in checked)
            ]

    for report in reports:
        for url in report.whitelist_missing:
            warnings.append(f"whitelist source not checked in batch {report.number}: {url}")
        if report.error:
            warnings.append(f"batch {report.number}: {report.error}")
    if batches and all(r.error and not r.calls and "skipped:" not in r.error for r in reports):
        raise CrawlError("every batch failed: " + "; ".join(r.error or "" for r in reports))
    event_urls = [src.url for e in events.values() for src in e.sources]
    swept = {
        url: "events"
        if any(_same_source(url, u) for u in event_urls)
        else "unreachable"
        if any(_same_source(url, u) for u in unreachable)
        else "empty"
        for url in read_sources
    }
    keep_after = today - timedelta(days=flyers.FLYER_CACHE_KEEP_DAYS)
    flyer_cache = flyer_cache.model_copy(
        update={
            "updated_at": datetime.now(UTC).replace(microsecond=0),
            "files": {k: v for k, v in flyer_cache.files.items() if v.last_seen >= keep_after},
        }
    )
    return CrawlResult(
        events=sorted(events.values(), key=_sort_key),
        batches=reports,
        usage=usage,
        warnings=warnings,
        skipped_places=skipped,
        municipality_of=municipality_of,
        flyer_cache=flyer_cache,
        instagram_cache=instagram.prune_instagram(insta_cache, today, config) if insta_on else None,
        page_cache=pages.prune(page_cache, today).model_copy(
            update={"updated_at": datetime.now(UTC).replace(microsecond=0)}
        ),
        swept=swept,
        index=index,
    )


def _add_items(
    items: Sequence[dict[str, Any]],
    report: BatchReport,
    events: dict[str, Event],
    *,
    config: Config,
    index: PlaceIndex,
    blocked: Sequence[str],
    today: date,
    seen: Sequence[dict[str, Any]] = (),
    known: Mapping[str, Event] | None = None,
) -> None:
    """Validate raw event candidates and known events found again (fresh or cached) and add
    them to ``events``."""
    found, rejected = events_from_answer(
        {"events": list(items)},
        config=config,
        places=index,
        blocked=blocked,
        today=today,
        mains=known,
    )
    again, unknown = seen_events(seen, known or {}, config=config, blocked=blocked, today=today)
    found += again
    report.rejected += rejected + unknown
    for event in found:
        events[event.id] = merge.combine(events[event.id], event) if event.id in events else event
    report.events += len(found)


def _run_pages_call(
    config: Config,
    runner: Runner,
    batch: Batch,
    call: CrawlCall,
    report: BatchReport,
    events: dict[str, Event],
    *,
    today: date,
    blocked: Sequence[str],
    prompts_dir: Path,
    index: PlaceIndex,
    step: str,
    prefix: str,
    cache: PagesFile,
) -> list[str]:
    """Let the AI read changed source pages from their text (no web access); cache what it
    found per page. Returns the URLs of the pages read (none if the call failed)."""
    report.last_usage = Usage()
    refs = [f"page {i}" for i in range(1, len(call.pages) + 1)]
    request = AiRequest(
        step=step,
        model=config.models.events,
        prompt=render_prompt(
            config,
            batch,
            today=today,
            blocked=blocked,
            max_searches=0,
            prompts_dir=prompts_dir,
            call=call,
        ),
        schema=answer_schema(config.tag_ids, files=refs),
        blocked_domains=blocked,
        max_searches=0,
        web=False,
    )
    try:
        result = runner.run(request)
    except AiError as exc:
        _skip(report, prefix + str(exc))
        _log(f"batch {batch.number}: {prefix}{exc}")
        return []
    report.calls += 1
    report.last_usage = result.usage
    report.usage = report.usage.add(result.usage)
    note = str(result.data.get("notes") or "").strip()
    if note:
        report.notes = "\n".join(filter(None, [report.notes, prefix + note]))
    by_page: dict[str, list[dict[str, Any]]] = {t.url: [] for t in call.pages}
    for item in result.data.get("events") or []:
        if not isinstance(item, dict):
            continue
        urls = [str(s.get("url", "")) for s in item.get("sources") or []]
        owner = next(
            (t for ref, t in zip(refs, call.pages, strict=True) if ref == item.get("file")),
            next(
                (t for t in call.pages if any(_same_source(t.url, u) for u in urls)),
                call.pages[0],
            ),
        )
        by_page[owner.url].append({k: v for k, v in item.items() if k != "file"})
    seen_by_page: dict[str, list[dict[str, Any]]] = {t.url: [] for t in call.pages}
    for item in result.data.get("known_seen") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("source_url") or "")
        owner = next(
            (t for ref, t in zip(refs, call.pages, strict=True) if ref == item.get("file")),
            next((t for t in call.pages if _same_source(t.url, url)), call.pages[0]),
        )
        seen_by_page[owner.url].append({k: v for k, v in item.items() if k != "file"})
    for text in call.pages:
        old = cache.pages.get(text.url)
        cache.pages[text.url] = PageCacheEntry(
            mode="text",
            sha256=text.sha256,
            version=pages.PAGE_CACHE_VERSION,
            first_seen=old.first_seen if old else today,
            last_seen=today,
            last_changed=today,
            events=by_page[text.url],
            seen=seen_by_page[text.url],
        )
    _add_items(
        [item for items in by_page.values() for item in items],
        report,
        events,
        config=config,
        index=index,
        blocked=blocked,
        today=today,
        seen=[item for items in seen_by_page.values() for item in items],
        known={e.id: e for e in batch.known},
    )
    return [t.url for t in call.pages]


SOCIAL_HOSTS = ("instagram.com", "facebook.com")


def _from_social_post(event: Event) -> bool:
    """True if the event's primary source is a social media post. A fetch gets no content
    there, so a re-check call cannot confirm it; the Instagram step re-reads its cached posts
    instead."""
    primary = next(s.url for s in event.sources if s.primary)
    return is_blocked(primary, SOCIAL_HOSTS)


def _skip(report: BatchReport, reason: str) -> None:
    report.error = "; ".join(filter(None, [report.error, reason]))


def _sort_key(event: Event) -> tuple[date, str, str]:
    return (event.schedule.start_date, event.schedule.start_time or "", event.id)


def run(
    config: Config,
    *,
    dry_run: bool = False,
    limit_places: int | None = None,
    runner: Runner | None = None,
    data_dir: Path = DATA_DIR,
    today: date | None = None,
    fetch: flyers.Fetch | None = None,
) -> CrawlResult:
    """CLI entry point for ``--job events``: crawl, merge, write (unless ``dry_run``)."""
    today = today or date.today()
    runner = runner or make_runner(config)
    result = crawl(
        config,
        runner,
        data_dir=data_dir,
        limit_places=limit_places,
        today=today,
        fetch=fetch,
    )
    for warning in result.warnings:
        print(f"warning: crawl: {warning}", file=sys.stderr)
    u = result.usage
    print(
        f"crawl: {len(result.events)} events from {len(result.batches)} batches "
        f"({sum(len(r.places) for r in result.batches)} municipalities); "
        f"{u.web_searches} searches, {u.input_tokens + u.output_tokens} tokens, "
        f"~${u.cost_usd:.2f} at API prices, {u.duration_s:.0f}s"
        + (
            f"; {len(result.skipped_places)} municipalities skipped"
            if result.skipped_places
            else ""
        )
        + ("; dry run, nothing written" if dry_run else "")
    )
    for report in result.batches:
        if report.notes:
            print(f"crawl: note from batch {report.number}: {report.notes}")
    for event in result.events:
        s = event.schedule
        when = s.start_date.isoformat()
        if s.end_date and s.end_date != s.start_date:
            when += f" to {s.end_date}"
        time_ = f" {s.start_time}" if s.start_time else ""
        flag = "" if event.status is EventStatus.SCHEDULED else f" [{event.status}]"
        print(f"  {when}{time_}  {event.title.de} ({event.venue.place}){flag}")

    events_path = data_dir / "events.json"
    existing = load_json(events_path, EventsFile, CrawlError)
    if existing is not None and result.index is not None:
        relocated, changes = relocate(existing.events, result.index)
        for line in changes:
            print(f"crawl: venues: {line}")
        existing = existing.model_copy(update={"events": relocated})
    report = merge.MergeReport()
    merged = merge.apply(
        existing,
        result.events,
        today=today,
        municipality_of=result.municipality_of,
        decide=merge.ai_decider(
            runner, config.models.merge, config.excluded_topics, config.tag_ids
        ),
        report=report,
        excluded_title=config.excluded_title,
        course_domains=config.excluded_course_domains,
    )
    result.merge = report
    result.before = list(existing.events) if existing is not None else []
    result.stored = list(merged.events)
    print(
        f"merge: {len(report.added)} new, {len(report.updated)} updated "
        f"({len(report.merged_fuzzy)} by similarity), {len(report.cancelled)} cancelled, "
        f"{len(report.postponed)} postponed, "
        f"{len(report.excluded)} excluded by topic, {len(report.deleted)} past deleted"
        + (f", {len(report.retagged)} retagged" if report.retagged else "")
        + (f", {len(report.grouped)} occasions grouped" if report.grouped else "")
    )
    offers = sum("(offer)" in r.reason for b in result.batches for r in b.rejected) + sum(
        reason == merge.OFFER for reason in report.excluded.values()
    )
    print(f"crawl: {kind_shares(merged.events, today, config.window.display_days, offers)}")
    if not dry_run:
        write_json(events_path, merged.model_dump(mode="json", by_alias=True))
        if result.flyer_cache is not None and result.flyer_cache.files:
            write_json(data_dir / "flyers.json", result.flyer_cache.model_dump(mode="json"))
        if result.page_cache is not None and result.page_cache.pages:
            write_json(data_dir / "pages.json", result.page_cache.model_dump(mode="json"))
        if result.instagram_cache is not None and (
            result.instagram_cache.accounts or result.instagram_cache.posts
        ):
            write_json(data_dir / "instagram.json", result.instagram_cache.model_dump(mode="json"))
        state_path = data_dir / "state.json"
        state = load_json(state_path, State, CrawlError) or State()
        now = datetime.now(UTC).replace(microsecond=0)
        state.last_run["events"] = now
        state.last_usage["events"] = result.usage
        write_json(state_path, state.model_dump(mode="json"))
        from letsgau import discovery

        blacklist = _load_list(Path(config.sources.blacklist_file), BlacklistEntry)
        sources = discovery.record_hits(
            discovery.load_sources(data_dir),
            result.events,
            result.municipality_of,
            sorted({e.domain for e in blacklist if e.domain}),
            today,
        )
        swept, dormant = discovery.record_sweeps(sources, result.swept, today)
        discovery.save_sources(swept or sources, data_dir)
        with_events = sum(r == "events" for r in result.swept.values())
        print(
            f"crawl: sources: {len(result.swept)} read, {with_events} with events"
            + (f"; now dormant: {', '.join(dormant)}" if dormant else "")
        )
        print(f"crawl: wrote {events_path} ({len(merged.events)} events)")
    return result


FOLDABLE_KINDS = (EventKind.EVENT, EventKind.ROUTINE, EventKind.COURSE)
"""The kinds a stored event can have (``offer`` is removed by the merge)."""


def kind_shares(events: Sequence[Event], today: date, days: int, offers: int = 0) -> str:
    """One summary line on what the calendar shows in its display window: entries by kind,
    the share of religion as primary tag, and the offers dropped in this run."""
    end = today + timedelta(days=days)
    shown = [e for e in events if e.schedule.start_date < end and e.schedule.last_date >= today]
    if not shown:
        return "shown: no events in the display window"
    by_kind = {k: sum(e.kind is k for e in shown) for k in FOLDABLE_KINDS}
    unclassified = sum(e.kind is None for e in shown)
    religion = sum(e.primary_tag == "religion" for e in shown)

    def pct(n: int) -> str:
        return f"{n} ({round(100 * n / len(shown))} %)"

    return (
        f"shown in the next {days} days: {len(shown)} entries, "
        + ", ".join(f"{k.value} {pct(n)}" for k, n in by_kind.items())
        + (f", unclassified {unclassified}" if unclassified else "")
        + f"; religion as primary tag {pct(religion)}; offers dropped in this run: {offers}"
    )


# --- source check (letsgau sources) -----------------------------------------------------


def list_sources(
    config: Config, places_path: Path = DATA_DIR / "places.json"
) -> list[WhitelistEntry]:
    """Whitelist with templates expanded for the municipalities in ``places_path``."""
    whitelist = _load_list(Path(config.sources.whitelist_file), WhitelistEntry)
    places_file = load_json(places_path, PlacesFile, CrawlError)
    municipalities = [g.name for g in group_places(places_file.places)] if places_file else []
    return expand_whitelist(whitelist, municipalities)


def check_url(url: str, timeout: float = 20.0) -> str:
    """HTTP status of ``url`` as text (``200``, ``404``, ``error: ...``)."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": "letsgau source check"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return str(response.status)
    except urllib.error.HTTPError as exc:
        return str(exc.code)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return f"error: {exc}"


_log = logger("crawl")
