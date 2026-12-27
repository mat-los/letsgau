"""Merge stage: combine crawl results with ``data/events.json``.

Steps (docs/CONCEPT.md, "Pipeline", step 5):

1. **Deterministic matching.** A crawled event matches a stored one if the ids are
   equal, or if the dates overlap, the place is in the same municipality (or both
   name the same venue on a shared source page), the start times on a shared day
   (``start_time`` or that day's ``opening_hours``, when both are known) are at
   most two hours apart and the
   normalized titles are similar (:func:`title_similarity`). Clear matches are
   merged: the stored id stays, texts/schedule/status come from the crawl,
   sources are appended.
2. **AI tie-break.** Unclear pairs (similarity between :data:`UNCLEAR` and
   :data:`CLEAR`) are decided by the merge model (default Haiku) with yes/no. The
   same call checks every new and stored event against ``excluded_topics``;
   matches are dropped (new) or removed (stored) and logged.
   The same call groups acts of one occasion: entries at the same venue on the same day
   that a club announced one post per band (:func:`occasion_groups`). The merge model names
   the occasion; the code adds a main event and makes the acts its programme items.
3. **Status.** Cancellations and postponements come from the crawl. An event that is
   not found again keeps its status: a missing hit in an AI search is no evidence that
   it was dropped.
4. **Cleanup.** Events that ended before yesterday are deleted.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

from letsgau.build import hours_today
from letsgau.models import (
    Event,
    EventKind,
    EventsFile,
    EventSource,
    EventStatus,
    LocalizedText,
    OpeningHours,
    Schedule,
)
from letsgau.util import PROMPTS_DIR, UMLAUTS, logger, prompt_env

CLEAR = 0.85
"""Title similarity from which a pair is merged without asking the AI."""
UNCLEAR = 0.5
"""Title similarity from which a pair is sent to the AI tie-break."""
SERIES_SLOT = 0.4
"""Title similarity from which a single event on one day of a series at the same start time
goes to the AI tie-break (see :func:`same_slot`)."""
MAX_TIME_GAP_MINUTES = 120
FOLD_SIMILARITY = 0.7
"""Title similarity from which a main event's only programme item on the same day is the
same occasion again and is folded into it (see :func:`fold_lone_items`)."""

_STOPWORDS = frozenset(
    {
        *("der", "die", "das", "den", "dem", "des", "und", "in", "im", "am", "an", "auf"),
        *("mit", "zum", "zur", "von", "vom", "fuer", "bei", "ein", "eine", "einer"),
        *("the", "a", "of", "and", "at", "on", "for", "with", "to", "by", "vs", "gegen"),
        # weekday words: "Markt (freitags)" and "Markt (samstags)" are one series; the
        # dates decide whether two entries overlap (see days_overlap)
        *("montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag"),
        *("montags", "dienstags", "mittwochs", "donnerstags", "freitags", "samstags"),
        *("sonntags", "sonnabend", "sonnabends", "wochentags", "werktags", "wochenende"),
        *("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"),
        *("mondays", "tuesdays", "wednesdays", "thursdays", "fridays", "saturdays"),
        *("sundays", "weekdays", "weekend", "weekends"),
        # generic prefixes of a title ("Film: …", "Kino: …"): the rest decides
        *("film", "kino", "cinema", "movie"),
    }
)


# --- similarity ---------------------------------------------------------------------


def title_tokens(title: str, places: Iterable[str] = ()) -> list[str]:
    """Normalized title words without stop words, years and place names."""
    text = unicodedata.normalize("NFKD", title.lower().translate(UMLAUTS))
    text = text.encode("ascii", "ignore").decode()
    words = re.findall(r"[a-z0-9]+", text)
    place_words = {
        w for p in places for w in re.findall(r"[a-z0-9]+", p.lower().translate(UMLAUTS))
    }
    return [
        w
        for w in words
        if w not in _STOPWORDS
        and not re.fullmatch(r"(19|20)\d\d", w)
        and not any(w.startswith(pw) for pw in place_words if len(pw) > 3)
    ]


_BRACKETS = re.compile(r"\s*\([^()]*\)")
"""A bracketed addition to a title: "Weihnachtsmarkt (Auftritt Blaskapelle Hohenfurch)"."""


def title_similarity(a: str, b: str, places: Iterable[str] = ()) -> float:
    """0..1; sequence ratio or word overlap, whichever is higher.

    Bracketed additions ("(Auftritt Blaskapelle Hohenfurch)") are also scored without, but
    that score is capped below :data:`CLEAR`: it may send a pair to the AI tie-break, never
    merge it on its own, since a bracket can be what tells two events apart ("Führung
    (Kinder)" and "Führung (Erwachsene)")."""
    places = list(places)
    score = _title_score(a, b, places)
    bare_a, bare_b = _BRACKETS.sub("", a).strip(), _BRACKETS.sub("", b).strip()
    if (bare_a, bare_b) != (a.strip(), b.strip()) and bare_a and bare_b:
        score = max(score, min(_title_score(bare_a, bare_b, places), CLEAR - 0.01))
    return score


def _title_score(a: str, b: str, places: list[str]) -> float:
    ta, tb = title_tokens(a, places), title_tokens(b, places)
    if not ta or not tb:
        ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return 0.0
    if ta == tb:
        return 1.0
    ratio = SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()
    sa, sb = set(ta), set(tb)
    jaccard = len(sa & sb) / len(sa | sb)
    score = max(ratio, jaccard)
    small, large = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    if small <= large:  # one title contains the other, e.g. "Weihnachtszauber"
        distinctive = len(small) >= 2 or len(next(iter(small))) >= 8
        score = max(score, 0.9 if distinctive else 0.7)
    return round(score, 3)


def _minutes(value: str | None) -> int | None:
    if not value:
        return None
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def all_days(s: Schedule) -> set[date]:
    """Every day of a schedule: its ``dates``, or each day of the range."""
    if s.dates:
        return set(s.dates)
    return {s.start_date + timedelta(days=i) for i in range((s.last_date - s.start_date).days + 1)}


def _shared_days(a: Event, b: Event) -> set[date]:
    if a.schedule.start_date > b.schedule.last_date or b.schedule.start_date > a.schedule.last_date:
        return set()
    return all_days(a.schedule) & all_days(b.schedule)


def _start_on(event: Event, day: date) -> int | None:
    """Start time on ``day`` in minutes: that day's ``opening_hours`` entry if it is a start time
    (``from`` equals ``to``: a screening, a guided tour on three dates at 18:00 and 19:00),
    else ``start_time``. Opening-hour ranges (a market open 14:00 to 18:00) are no start time."""
    if event.schedule.all_day:
        return None
    hours = hours_today(event, day)
    if hours and ":" in hours and len(hours) == 5:  # "20:00", not a range
        return _minutes(hours)
    return _minutes(event.schedule.start_time)


def _times_on_shared_days(a: Event, b: Event) -> list[tuple[date, int, int]]:
    """(day, start of ``a``, start of ``b``) on each shared day where both starts are known."""
    result = []
    for day in sorted(_shared_days(a, b)):
        ta, tb = _start_on(a, day), _start_on(b, day)
        if ta is not None and tb is not None:
            result.append((day, ta, tb))
    return result


def venue_key(name: str | None) -> str:
    """Venue name as lower-case letters and digits (``Gasthof Janser`` -> ``gasthofjanser``)."""
    text = unicodedata.normalize("NFKD", (name or "").lower().translate(UMLAUTS))
    return "".join(re.findall(r"[a-z0-9]+", text.encode("ascii", "ignore").decode()))


def same_place(new: Event, old: Event, municipality_of: Mapping[str, str] | None = None) -> bool:
    """Same municipality, or the same named venue on a shared source page.

    The second case catches an event that one listing files under the wrong municipality
    (a venue in Schongau on the Altenstadt page of a regional calendar). Both conditions are
    needed: a venue name alone is not unique ("Marienplatz", "Pfarrsaal" exist in several
    places)."""
    m = municipality_of or {}
    place_a = m.get(new.venue.place, new.venue.place).casefold()
    place_b = m.get(old.venue.place, old.venue.place).casefold()
    if place_a == place_b:
        return True
    venue = venue_key(new.venue.name)
    return (
        bool(venue)
        and venue == venue_key(old.venue.name)
        and bool({s.url for s in new.sources} & {s.url for s in old.sources})
    )


def _active_days(s: Schedule) -> set[date] | None:
    """The single days of a schedule with ``dates``; ``None`` for a continuous range."""
    return set(s.dates) if s.dates else None


def days_overlap(a: Schedule, b: Schedule) -> bool:
    """True if both schedules have at least one actual day in common."""
    if a.start_date > b.last_date or b.start_date > a.last_date:
        return False
    da, db = _active_days(a), _active_days(b)
    if da is None and db is None:
        return True
    if da is not None and db is not None:
        return bool(da & db)
    days, other = (da, b) if da is not None else (db, a)
    return any(other.start_date <= d <= other.last_date for d in days or ())


def covers(a: Schedule, b: Schedule) -> bool:
    """True if every day of ``b`` is a day of ``a`` and ``a`` has more days."""

    return all_days(b) < all_days(a)


def candidate_score(
    new: Event,
    old: Event,
    municipality_of: Mapping[str, str] | None = None,
    *,
    roles: bool = True,
) -> float:
    """Similarity of two events, 0 if date, place, time or role rule them out.

    A program item (``parent_id`` set) never matches a main event and vice versa
    (``roles=False`` skips that rule, see :func:`item_score`).
    """
    if roles and (new.parent_id is None) != (old.parent_id is None):
        return 0.0
    if not same_place(new, old, municipality_of):
        return 0.0
    if not days_overlap(new.schedule, old.schedule):
        return 0.0
    times = _times_on_shared_days(new, old)
    if times and min(abs(ta - tb) for _, ta, tb in times) > MAX_TIME_GAP_MINUTES:
        return 0.0
    m = municipality_of or {}
    place_a = m.get(new.venue.place, new.venue.place).casefold()
    place_b = m.get(old.venue.place, old.venue.place).casefold()
    # venue names count like place names: "Lagerhaus-Kino: Heimsuchung" = "Heimsuchung"
    places = {new.venue.place, old.venue.place, place_a, place_b}
    places |= {v for v in (new.venue.name, old.venue.name) if v}
    return title_similarity(new.title.de, old.title.de, places)


def item_score(
    event: Event,
    item: Event,
    events: Mapping[str, Event],
    municipality_of: Mapping[str, str] | None = None,
) -> float:
    """Score of an event without ``parent_id`` against a stored program item, 0 if no match.

    The merge makes acts of one occasion program items of a main event it adds
    (:func:`occasion_groups`), but the crawl does not know that link: it reports the act again
    as an event of its own, under a new id if the title changed. Such a report matches the item
    if the titles are clearly the same (:data:`CLEAR`) and closer to the item than to the
    item's main event, so a crawled main event ("Mittelaltermarkt") never lands in one of its
    items ("Mittelaltermarkt: Band Xy").
    """
    if event.parent_id is not None or item.parent_id is None:
        return 0.0
    score = candidate_score(event, item, municipality_of, roles=False)
    if score < CLEAR:
        return 0.0
    parent = events.get(item.parent_id)
    if parent is not None and candidate_score(event, parent, municipality_of, roles=False) >= score:
        return 0.0
    return score


def adopt_score(
    item: Event,
    event: Event,
    events: Mapping[str, Event],
    municipality_of: Mapping[str, str] | None = None,
) -> float:
    """Score of a crawled programme item against a stored event without ``parent_id``, 0 if
    no match: the crawl links an act to a known main event ("Kinderchor auf dem
    Weihnachtsmarkt" under "Schongauer Weihnachtszauber") that an earlier run stored as an
    event of its own. It matches if the titles are clearly the same (:data:`CLEAR`) and the
    stored event is a single-day event that is neither the item's main event nor a main event
    of other items; the stored event then becomes the item."""
    if item.parent_id is None or event.parent_id is not None or event.id == item.parent_id:
        return 0.0
    if all_days(event.schedule) != {event.schedule.start_date}:
        return 0.0
    if any(e.parent_id == event.id for e in events.values()):
        return 0.0
    score = candidate_score(item, event, municipality_of, roles=False)
    return score if score >= CLEAR else 0.0


def clear_by_source(
    new: Event, old: Event, municipality_of: Mapping[str, str] | None = None
) -> bool:
    """Same slot (day, start time, municipality), a shared source page and a title score of at
    least :data:`UNCLEAR`: the same page describes one event twice under different titles
    ("Gospelchor-Probe 'Get Together'" / "Gospelchor-Projekt: Probe"). Merged without the
    AI, so duplicates do not survive a failed tie-break."""
    if not same_slot(new, old, municipality_of):
        return False
    if not {s.url for s in new.sources} & {s.url for s in old.sources}:
        return False
    return candidate_score(new, old, municipality_of) >= UNCLEAR


def same_slot(new: Event, old: Event, municipality_of: Mapping[str, str] | None = None) -> bool:
    """Same start time (both known) on a shared day, same place, same role.

    Such pairs go to the AI tie-break even when their titles share few words
    ("Fibromyalgiesymposium in Schongau" vs. "Symposium Fibromyalgie"). The start time of a
    day may come from ``opening_hours`` (see :func:`_start_on`). On the first day of both any
    title qualifies; on a later shared day (a single event on one date of a series:
    "Clubabend" on 18 and 25 Nov vs. "Bilderschau" on 25 Nov) the titles need a score of at
    least :data:`SERIES_SLOT`, or every weekly series would pair with every event at its time.
    """
    if (new.parent_id is None) != (old.parent_id is None):
        return False
    if not same_place(new, old, municipality_of):
        return False
    same_time = [day for day, ta, tb in _times_on_shared_days(new, old) if ta == tb]
    if not same_time:
        return False
    if new.schedule.start_date == old.schedule.start_date in same_time:
        return True
    return candidate_score(new, old, municipality_of) >= SERIES_SLOT


# --- combining ----------------------------------------------------------------------


def merge_sources(old: list[EventSource], new: list[EventSource]) -> list[EventSource]:
    """Union by URL; the stored primary source stays primary."""
    by_url = {s.url: s for s in old}
    for source in new:
        if source.url in by_url:
            kept = by_url[source.url]
            by_url[source.url] = kept.model_copy(
                update={"last_seen": max(kept.last_seen, source.last_seen)}
            )
        else:
            by_url[source.url] = source.model_copy(update={"primary": False})
    merged = list(by_url.values())
    if sum(s.primary for s in merged) != 1:
        merged = [s.model_copy(update={"primary": i == 0}) for i, s in enumerate(merged)]
    return merged


def merge_hours(old: Schedule, new: Schedule) -> list[OpeningHours] | None:
    """The stored opening hours, updated by the fresh ones: an entry of ``new`` replaces the
    entry of ``old`` for the same days; entries for other days are added."""
    if not new.opening_hours:
        return old.opening_hours
    fresh = {h.days for h in new.opening_hours}
    kept = [h for h in old.opening_hours or [] if h.days not in fresh]
    return kept + list(new.opening_hours)


MAX_TAGS = 3

NARROW_TAG = "seniors"
"""A tag only for events made for its audience ("Seniorennachmittag"), never for ones it may
like too (a Christmas market). Stored events with it as primary tag go to the merge model's
classification again in every run: an extraction that gave a Christmas market this tag once
kept it through ``known_seen`` confirmations and :func:`merge_tags`. When the merge model
moves the primary tag away from it, the tag is dropped, so a later crawl cannot promote it
again."""


def merge_tags(new: Event, old: Event) -> list[str]:
    """The fresh tags first (their primary tag stays primary), then stored ones they lack, at
    most :data:`MAX_TAGS`: a duplicate found under two categories keeps both."""
    tags = list(new.tags)
    for tag in old.tags:
        if tag not in tags and len(tags) < MAX_TAGS:
            tags.append(tag)
    return tags


def combine(old: Event, new: Event) -> Event:
    """Update a stored event with a fresh crawl result; the stored id stays."""
    texts: dict[str, Any] = {}
    schedule = new.schedule
    if covers(old.schedule, new.schedule):
        # only part of a known multi-day event or series (one day, or the Saturdays of a
        # Friday/Saturday market): keep the full schedule and its texts
        schedule = old.schedule.model_copy(
            update={"opening_hours": merge_hours(old.schedule, new.schedule)}
        )
        texts = {"title": old.title, "description": old.description}
    return new.model_copy(
        update={
            **texts,
            "id": old.id,
            "parent_id": new.parent_id or old.parent_id,
            "kind": new.kind or old.kind,
            "schedule": schedule,
            "tags": merge_tags(new, old),
            "sources": merge_sources(old.sources, new.sources),
            "first_seen": min(old.first_seen, new.first_seen),
            "last_verified": max(old.last_verified, new.last_verified),
        }
    )


# --- AI tie-break and topic check -----------------------------------------------------


@dataclass
class Pair:
    number: int
    new: Event
    old: Event
    score: float
    main: Event | None = None
    """The main event both entries are programme items of, if they share one: two items of one
    market in the same slot are usually one act from two sources (shown to the merge model)."""


@dataclass
class Decisions:
    same: set[int] = field(default_factory=set)
    """Numbers of the pairs that are the same event."""
    excluded: dict[str, str] = field(default_factory=dict)
    """Event id -> matching excluded topic."""
    kinds: dict[str, str] = field(default_factory=dict)
    """Event id -> ``event`` | ``routine`` | ``course`` (classification task)."""
    primary: dict[str, str] = field(default_factory=dict)
    """Event id -> the primary tag the merge model would give it."""
    occasions: list[Occasion] = field(default_factory=list)
    """Acts of one occasion (task 4): grouped under a main event."""


@dataclass
class Occasion:
    """Entries the merge model calls acts of one occasion, with the occasion's texts."""

    ids: list[str]
    title: LocalizedText
    description: LocalizedText


def occasion_groups(events: Iterable[Event]) -> list[list[Event]]:
    """Candidates for task 4: single-day events at the same named venue on the same day,
    two or more per group. Programme items, series and cancelled events are left out."""
    by_key: dict[tuple[date, str, str], list[Event]] = {}
    for event in events:
        s = event.schedule
        if (
            event.parent_id
            or not event.venue.name
            or s.dates
            or s.last_date != s.start_date
            or event.status in (EventStatus.CANCELLED, EventStatus.POSTPONED)
        ):
            continue
        key = (s.start_date, event.venue.place.casefold(), venue_key(event.venue.name))
        by_key.setdefault(key, []).append(event)
    return [group for group in by_key.values() if len(group) >= 2]


Decide = Callable[..., Decisions]
"""AI step: ``(unclear pairs, events for the topic check, events to classify, occasion
groups) -> decisions``; the last two arguments are optional (groups are passed only when
there are any)."""

OFFER = "not an event (offer)"
"""Reason for a known event the crawl found again and called an offer (``MergeReport.excluded``).
Only the crawl model, which read the source, removes entries as offers: the merge model sees one
line per event and, in the live test, called a Christmas market and themed sauna nights offers."""
COURSE_SERIES = "course over several sessions (course_series)"
"""Reason for a course that is booked as a whole series; also only reported by the crawl model."""
DROPPED_KINDS = {EventKind.OFFER: OFFER, EventKind.COURSE_SERIES: COURSE_SERIES}
"""Kinds that are never listed or stored, with the reason."""
KINDS = ("event", "routine", "course")


def decision_schema(tag_ids: Sequence[str] = ()) -> dict[str, Any]:
    pair = {
        "type": "object",
        "properties": {"pair": {"type": "integer"}, "same_event": {"type": "boolean"}},
        "required": ["pair", "same_event"],
        "additionalProperties": False,
    }
    excluded = {
        "type": "object",
        "properties": {"id": {"type": "string"}, "topic": {"type": "string"}},
        "required": ["id", "topic"],
        "additionalProperties": False,
    }
    classified = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "kind": {"type": "string", "enum": list(KINDS)},
            "primary_tag": {"type": "string", **({"enum": list(tag_ids)} if tag_ids else {})},
        },
        "required": ["id", "kind", "primary_tag"],
        "additionalProperties": False,
    }
    text = {"type": "string"}
    occasion = {
        "type": "object",
        "properties": {
            "ids": {"type": "array", "items": {"type": "string"}},
            "title_de": text,
            "title_en": text,
            "description_de": text,
            "description_en": text,
        },
        "required": ["ids", "title_de", "title_en", "description_de", "description_en"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "pairs": {"type": "array", "items": pair},
            "excluded": {"type": "array", "items": excluded},
            "classified": {"type": "array", "items": classified},
            "occasions": {"type": "array", "items": occasion},
        },
        "required": ["pairs", "excluded", "classified", "occasions"],
        "additionalProperties": False,
    }


def render_prompt(
    pairs: Sequence[Pair],
    new_events: Sequence[Event],
    topics: Sequence[str],
    classify: Sequence[Event] = (),
    tag_ids: Sequence[str] = (),
    groups: Sequence[Sequence[Event]] = (),
) -> str:
    env = prompt_env(PROMPTS_DIR)
    return env.get_template("merge.md").render(
        pairs=pairs,
        new_events=new_events,
        topics=topics,
        classify=classify,
        tag_ids=tag_ids,
        groups=groups,
    )


def parse_occasions(items: Iterable[Any], groups: Sequence[Sequence[Event]]) -> list[Occasion]:
    """The model's occasions that name two or more ids of one candidate group."""
    group_of = {e.id: i for i, group in enumerate(groups) for e in group}
    found: list[Occasion] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        ids = list(dict.fromkeys(str(i) for i in item.get("ids") or []))
        texts = [
            str(item.get(k) or "").strip()
            for k in ("title_de", "title_en", "description_de", "description_en")
        ]
        if len(ids) < 2 or not all(texts) or any(i not in group_of for i in ids):
            continue
        if len({group_of[i] for i in ids}) != 1:
            continue
        found.append(
            Occasion(
                ids,
                LocalizedText(de=texts[0], en=texts[1]),
                LocalizedText(de=texts[2], en=texts[3]),
            )
        )
    return found


def ai_decider(
    runner: Any, model: str, topics: Sequence[str], tag_ids: Sequence[str] = ()
) -> Decide:
    """A :data:`Decide` that asks the merge model in one call per run."""
    from letsgau.ai_runner import AiError, AiRequest

    def decide(
        pairs: Sequence[Pair],
        new_events: Sequence[Event],
        classify: Sequence[Event] = (),
        groups: Sequence[Sequence[Event]] = (),
    ) -> Decisions:
        check = list(new_events) if topics else []
        classify = list(classify)
        if not pairs and not check and not classify and not groups:
            return Decisions()
        request = AiRequest(
            step="merge",
            model=model,
            prompt=render_prompt(pairs, check, topics, classify, tag_ids, groups),
            schema=decision_schema(tag_ids),
            web=False,
        )
        try:
            data = runner.run(request).data
        except AiError as exc:  # keep the run going: unclear pairs stay separate
            _log(f"AI tie-break failed, unclear pairs are kept separate: {exc}")
            return Decisions()
        known_ids = {e.id for e in check}
        listed = {e.id for e in classify}
        answers = [x for x in data.get("classified") or [] if x.get("id") in listed]
        return Decisions(
            same={int(p["pair"]) for p in data.get("pairs", []) if p.get("same_event")},
            excluded={
                x["id"]: x.get("topic", "")
                for x in data.get("excluded", [])
                if x.get("id") in known_ids
            },
            kinds={x["id"]: x["kind"] for x in answers if x.get("kind") in KINDS},
            primary={
                x["id"]: x["primary_tag"]
                for x in answers
                if x.get("primary_tag") and (not tag_ids or x["primary_tag"] in tag_ids)
            },
            occasions=parse_occasions(data.get("occasions") or [], groups),
        )

    return decide


def no_ai(
    _pairs: Sequence[Pair],
    _new: Sequence[Event],
    _classify: Sequence[Event] = (),
    _groups: Sequence[Sequence[Event]] = (),
) -> Decisions:
    """Decider without AI: unclear pairs stay separate, no topic check, no classification,
    no grouping of occasions."""
    return Decisions()


# --- the merge --------------------------------------------------------------------------


@dataclass
class MergeReport:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    merged_fuzzy: list[tuple[str, str]] = field(default_factory=list)
    """(crawled id, stored id) merged by similarity or AI."""
    excluded: dict[str, str] = field(default_factory=dict)
    cancelled: list[str] = field(default_factory=list)
    postponed: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    retagged: list[tuple[str, str, str]] = field(default_factory=list)
    """(id, old primary tag, new primary tag) changed by the classification task."""
    classified: list[str] = field(default_factory=list)
    """Ids of events that got their ``kind`` from the merge model."""
    grouped: list[tuple[str, list[str]]] = field(default_factory=list)
    """(main event id, programme item ids) of acts grouped into one occasion."""


def fold_lone_items(events: dict[str, Event]) -> list[tuple[str, str]]:
    """Fold a main event's only programme item into it (in place) when both are on the same
    single day and their titles are nearly the same: two sources of one occasion that the
    occasion grouping put under each other ("25 Jahre Plantsch - Jubiläumsfeier" with the item
    "25 Jahre Plantsch - Geburtstagsfeier"). The main event keeps its texts and gets the item's
    sources. Returns (item id, main id) pairs."""
    children: dict[str, list[Event]] = {}
    for event in events.values():
        if event.parent_id in events:
            children.setdefault(event.parent_id, []).append(event)
    folded = []
    for main_id, items in children.items():
        main = events[main_id]
        if len(items) != 1:
            continue
        item = items[0]
        if (
            item.schedule.start_date != main.schedule.start_date
            or item.schedule.last_date != item.schedule.start_date
            or main.schedule.last_date != main.schedule.start_date
            or title_similarity(item.title.de, main.title.de) < FOLD_SIMILARITY
            # "Rockabend: Yokio" under "Rockabend" names an act: a real programme item
            or set(title_tokens(main.title.de)) < set(title_tokens(item.title.de))
        ):
            continue
        events[main_id] = main.model_copy(
            update={
                "tags": merge_tags(main, item),
                "sources": merge_sources(main.sources, item.sources),
                "first_seen": min(main.first_seen, item.first_seen),
                "last_verified": max(main.last_verified, item.last_verified),
            }
        )
        del events[item.id]
        folded.append((item.id, main_id))
    return folded


def group_occasion(events: dict[str, Event], occasion: Occasion) -> tuple[str, list[str]] | None:
    """Make the acts of ``occasion`` programme items of a main event (in place). An act that
    already is a main event (has programme items) stays the main event; otherwise one is
    added with the occasion's texts, the acts' earliest start time, their most common tags
    and their sources. Returns (main id, item ids) or ``None`` if nothing was grouped."""
    from letsgau.crawl import event_id  # crawl imports this module

    members = [events[i] for i in occasion.ids if i in events and not events[i].parent_id]
    if len(members) < 2:
        return None
    parents = {e.parent_id for e in events.values() if e.parent_id}
    main = next((m for m in members if m.id in parents), None)
    if main is None:
        first = members[0]
        day = first.schedule.start_date
        main_id = event_id(day, occasion.title.de, first.venue.place)
        if main_id in events and main_id not in occasion.ids:
            return None  # an unrelated event with the same id
        times = sorted(t for m in members if (t := m.schedule.start_time))
        counts = Counter(t for m in members for t in m.tags)
        primary = Counter(m.primary_tag for m in members).most_common(1)[0][0]
        tags = [primary, *(t for t, _ in counts.most_common() if t != primary)][:MAX_TAGS]
        sources, seen = [], set()
        for m in members:
            src = next(s for s in m.sources if s.primary)
            if src.url not in seen:
                seen.add(src.url)
                sources.append(src.model_copy(update={"primary": not sources}))
        main = Event(
            id=main_id,
            title=occasion.title,
            description=occasion.description,
            venue=first.venue,
            schedule=Schedule(start_date=day, start_time=times[0] if times else None),
            primary_tag=primary,
            tags=tags,
            kind=EventKind.EVENT,
            sources=sources,
            first_seen=min(m.first_seen for m in members),
            last_verified=max(m.last_verified for m in members),
        )
        events[main_id] = main
    items = [m for m in members if m.id != main.id]
    for m in items:
        events[m.id] = m.model_copy(update={"parent_id": main.id})
    return main.id, [m.id for m in items]


def weekly_dates(event: Event) -> list[date] | None:
    """The single days of a weekly meeting stored only as a date range, or None.

    Without ``dates`` a range counts for every day. A ``routine`` or ``course`` that starts and
    ends on the same weekday, weeks apart, and has no opening hours meets on that weekday; an
    ``event`` (an exhibition, a market) may well run daily and is never changed."""
    s = event.schedule
    span = (s.last_date - s.start_date).days
    if event.kind not in (EventKind.ROUTINE, EventKind.COURSE) or s.dates or s.opening_hours:
        return None
    if span < 7 or span % 7:
        return None
    return [s.start_date + timedelta(days=n) for n in range(0, span + 1, 7)]


def classify(event: Event, kind: str | None, primary: str | None) -> Event:
    """Set an unclassified event's kind and move ``primary`` to the front of its tags (at most
    :data:`MAX_TAGS`); a demoted :data:`NARROW_TAG` is dropped."""
    update: dict[str, Any] = {}
    if event.kind is None and kind in ("event", "routine", "course"):
        update["kind"] = EventKind(kind)
    if primary and primary != event.primary_tag:
        dropped = {primary} | ({NARROW_TAG} if event.primary_tag == NARROW_TAG else set())
        tags = [primary, *(t for t in event.tags if t not in dropped)][:MAX_TAGS]
        update |= {"primary_tag": primary, "tags": tags}
    return event.model_copy(update=update) if update else event


def apply(
    existing: EventsFile | None,
    crawled: Iterable[Event],
    *,
    today: date,
    municipality_of: Mapping[str, str] | None = None,
    decide: Decide = no_ai,
    report: MergeReport | None = None,
    excluded_title: Callable[[str], str | None] | None = None,
) -> EventsFile:
    """Return the new ``events.json`` content.

    ``excluded_title`` returns the matching title pattern of an event title, if any.
    """
    report = report if report is not None else MergeReport()
    stored = {e.id: e for e in (existing.events if existing else [])}
    # stored events whose title matches ``excluded_title_patterns`` (also a pattern added
    # later) are removed without asking the AI; new ones are dropped by crawl.to_event
    for key, event in list(stored.items()):
        pattern = excluded_title(event.title.de) if excluded_title else None
        if pattern is not None:
            report.excluded[key] = f"title pattern {pattern!r}"
            _log(f"removed {event.title.de!r}: title pattern {pattern!r}")
            del stored[key]
    crawled = list(crawled)

    # 0. Duplicates already in storage: clear ones (similar title, shared days, same place)
    #    are merged directly, same-slot ones are asked in the same AI call.
    stored_pairs: list[Pair] = []
    clear_stored: list[Pair] = []
    open_events = [
        e for e in stored.values() if e.status not in (EventStatus.CANCELLED, EventStatus.POSTPONED)
    ]
    for i, old in enumerate(open_events):
        for new in open_events[i + 1 :]:
            score = candidate_score(new, old, municipality_of)
            as_item = max(
                item_score(new, old, stored, municipality_of),
                item_score(old, new, stored, municipality_of),
            )
            if as_item:
                clear_stored.append(Pair(0, new, old, as_item))
            elif score >= CLEAR or clear_by_source(new, old, municipality_of):
                clear_stored.append(Pair(0, new, old, score))
            elif score >= UNCLEAR or same_slot(new, old, municipality_of):
                stored_pairs.append(Pair(len(stored_pairs) + 1, new, old, score))

    # 1. Matching against stored events and earlier crawled events.
    target: dict[int, str | None] = {}  # crawled index -> id it merges into
    pairs: list[Pair] = []
    pool: dict[str, Event] = dict(stored)
    for i, event in enumerate(crawled):
        if event.id in pool:
            target[i] = event.id
            continue
        best_id, best = None, 0.0
        for other in pool.values():
            score = candidate_score(event, other, municipality_of)
            if score > best:
                best_id, best = other.id, score
        by_source = [o for o in pool.values() if clear_by_source(event, o, municipality_of)]
        if by_source and (best_id is None or best < CLEAR):
            best_id = max(by_source, key=lambda o: candidate_score(event, o, municipality_of)).id
            best = CLEAR
        if best_id is None or best < CLEAR:
            items = {
                o.id: max(
                    item_score(event, o, pool, municipality_of),
                    adopt_score(event, o, pool, municipality_of),
                )
                for o in pool.values()
            }
            item_id = max(items, key=lambda k: items[k], default=None)
            if item_id is not None and items[item_id]:
                best_id, best = item_id, items[item_id]
        if best_id is not None and best >= CLEAR:
            target[i] = best_id
        else:
            target[i] = None
            number = len(stored_pairs) + len(pairs) + 1
            if best_id is not None and best >= UNCLEAR:
                pairs.append(Pair(number, event, pool[best_id], best))
            else:
                slot = [o for o in pool.values() if same_slot(event, o, municipality_of)]
                if slot:
                    other = max(slot, key=lambda o: candidate_score(event, o, municipality_of))
                    score = candidate_score(event, other, municipality_of)
                    pairs.append(Pair(number, event, other, score))
        if target[i] is None:
            pool[event.id] = event

    # 2. One AI call: unclear pairs, the topic check of new events and the classification
    #    (kind, primary tag) of new events, of stored events without a kind and of stored
    #    events with the narrow primary tag (see NARROW_TAG).
    new_events = [e for i, e in enumerate(crawled) if target[i] is None]
    # stored events are checked too, so a topic added to excluded_topics later also removes
    # what is already in the calendar (cheap: one line per event for the merge model)
    unclassified = [e for e in open_events if e.kind is None or e.primary_tag == NARROW_TAG]
    for pair in [*stored_pairs, *pairs]:
        if pair.new.parent_id and pair.new.parent_id == pair.old.parent_id:
            pair.main = pool.get(pair.new.parent_id)
    args = ([*stored_pairs, *pairs], [*new_events, *open_events], [*new_events, *unclassified])
    groups = occasion_groups([*open_events, *new_events])
    decisions = decide(*args, groups) if groups else decide(*args)
    for pair in [*stored_pairs, *pairs]:
        verdict = "same event" if pair.number in decisions.same else "different"
        _log(
            f"tie-break {pair.number}: {pair.new.title.de!r} / {pair.old.title.de!r}"
            f" ({pair.new.schedule.start_date}): {verdict}"
        )
    alias: dict[str, str] = {}  # removed stored duplicate -> kept stored event
    for pair in [*clear_stored, *stored_pairs]:
        if pair.number and pair.number not in decisions.same:
            continue
        if {pair.new.id, pair.old.id} & alias.keys():
            continue
        keep, drop = sorted((pair.old, pair.new), key=lambda e: (e.first_seen, -len(e.sources)))
        stored[keep.id] = combine(stored[keep.id], stored[drop.id])
        del stored[drop.id]
        alias[drop.id] = keep.id
        report.merged_fuzzy.append((drop.id, keep.id))
    if alias:
        for key, event in stored.items():
            if event.parent_id in alias or event.postponed_to in alias:
                stored[key] = event.model_copy(
                    update={
                        "parent_id": alias.get(event.parent_id, event.parent_id),
                        "postponed_to": alias.get(event.postponed_to, event.postponed_to),
                    }
                )
        for i, t in target.items():
            if t in alias:
                target[i] = alias[t]
    for pair in pairs:
        if pair.number in decisions.same:
            index = next(i for i, e in enumerate(crawled) if e is pair.new)
            target[index] = alias.get(pair.old.id, pair.old.id)
    remap = {crawled[i].id: t for i, t in target.items() if t is not None and t != crawled[i].id}
    # A crawled event may have matched an earlier crawled one that the AI then merged into a
    # third: follow the chain to its end. It ends, as a target always comes earlier in the pool.
    for i, t in target.items():
        while t in remap:
            t = remap[t]
        target[i] = t
    remap = {crawled[i].id: t for i, t in target.items() if t is not None and t != crawled[i].id}
    report.merged_fuzzy.extend(remap.items())

    # 3. Apply, remapping parent and postponement links to stored ids.
    events = dict(stored)
    found: set[str] = set()
    for i, event in enumerate(crawled):
        new_id = target[i] or event.id  # a duplicate of an excluded new event goes with it
        if new_id not in stored and new_id in decisions.excluded:
            report.excluded[new_id] = decisions.excluded[new_id]
            _log(f"dropped {event.title.de!r}: excluded topic {decisions.excluded[new_id]!r}")
            continue
        event = event.model_copy(
            update={
                "parent_id": remap.get(event.parent_id, event.parent_id),
                "postponed_to": remap.get(event.postponed_to, event.postponed_to),
            }
        )
        key = target[i] or event.id
        if key in events:
            events[key] = combine(events[key], event)
            if key in stored and key not in report.updated:
                report.updated.append(key)
        else:
            events[key] = event
            report.added.append(key)
        found.add(key)

    for key in [k for k in stored if k in decisions.excluded and k in events]:
        report.excluded[key] = decisions.excluded[key]
        _log(f"removed {events[key].title.de!r}: excluded topic {decisions.excluded[key]!r}")
        del events[key]
        found.discard(key)

    for key in [k for k, e in events.items() if e.kind in DROPPED_KINDS]:
        report.excluded[key] = DROPPED_KINDS[events[key].kind]
        _log(f"removed {events[key].title.de!r}: {report.excluded[key]}")
        del events[key]
        found.discard(key)

    for occasion in decisions.occasions:
        grouped = group_occasion(events, occasion)
        if grouped:
            report.grouped.append(grouped)
            _log(f"grouped {', '.join(grouped[1])} under {grouped[0]}")
    for item_id, main_id in fold_lone_items(events):
        report.merged_fuzzy.append((item_id, main_id))
        if item_id in found:
            found.discard(item_id)
            found.add(main_id)
        _log(f"folded {item_id} into {main_id}: the same occasion")

    for key, kind in decisions.kinds.items():
        if key not in events:
            continue
        before = events[key]
        events[key] = classify(before, kind, decisions.primary.get(key))
        if before.kind is None and events[key].kind is not None:
            report.classified.append(key)
        if events[key].primary_tag != before.primary_tag:
            new_tag = events[key].primary_tag
            report.retagged.append((key, before.primary_tag, new_tag))
            _log(f"{before.title.de!r}: primary tag {before.primary_tag} -> {new_tag}")

    for key, event in events.items():  # after the classification: the rule needs the kind
        dates = weekly_dates(event)
        if dates:
            schedule = event.schedule.model_copy(update={"dates": dates})
            events[key] = event.model_copy(update={"schedule": schedule})
            _log(f"{event.title.de!r}: weekly, {len(dates)} dates instead of every day")

    for key in found:
        status = events[key].status
        if status is EventStatus.CANCELLED:
            report.cancelled.append(key)
        elif status is EventStatus.POSTPONED:
            report.postponed.append(key)

    # A programme item found again confirms its main event (a main event made from acts of
    # one occasion has no source page of its own).
    for key in list(found):
        main_id = events[key].parent_id
        if main_id in events and main_id not in found:
            found.add(main_id)
            main = events[main_id]
            verified = max(main.last_verified, events[key].last_verified)
            events[main_id] = main.model_copy(update={"last_verified": verified})

    # 4. Cleanup.
    yesterday = today - timedelta(days=1)
    kept = []
    for event in events.values():
        if event.schedule.last_date >= yesterday:
            kept.append(event)
        else:
            report.deleted.append(event.id)
    ids = {e.id for e in kept}
    kept = [
        e if e.parent_id is None or e.parent_id in ids else e.model_copy(update={"parent_id": None})
        for e in kept
    ]
    kept.sort(key=lambda e: (e.schedule.start_date, e.schedule.start_time or "", e.id))
    return EventsFile(updated_at=datetime.now(UTC).replace(microsecond=0), events=kept)


_log = logger("merge")
