"""Planning a party from a profile — scenario in, ledger out (SAPRS 14.11, AIG 21 step 16).

This module is the installer's architecture pointed at a party: a pure planner whose
input is a profile plus a corpus and whose output is one frozen, countable schedule.
`apps/installer/plan.py` is the precedent `ai/HANDOFF.md` names for this milestone —
no effects, no `exists()`-style peeks, everything a review needs visible as data. The
executor that carries the plan out is `party_sim.py`; keeping the two apart is what
lets `tests/unit/test_party_scenario.py` review a 24,000-request party in four
milliseconds, and what makes "what would this party do?" a function call rather than
a log to read afterwards.

Three rules the types enforce:

* **The plan is complete before anything runs.** Guest actions, operator actions and
  chaos events all come out of `plan()`; a driver method that invents work at run
  time is a schedule nobody reviewed, and #44's finding ("a rule stated in two of
  three places") is how this file would fail if it let that happen.
* **One seeded stream.** Every choice draws from one `random.Random(seed)` in a fixed
  order — minute, guest, action kind — so the same profile plus corpus plus seed
  replays identically. The existing party files argue this in prose
  (`test_queue_and_playback.py`); this is that argument as a planner.
* **Rates are arithmetic, not vibes.** `ExpectedCounts` equals the profile's own
  products — `guests * minutes * rate` — exactly, per activity kind. A plan that
  quietly under-plans an action class is the same quiet-shortfall bug as #59's cover
  pass reporting "unavailable" for work it never attempted.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from tests.support.party_profiles import PartyProfile

#: How many of a guest's three-per-minute searches are the JSON API rather than the
#: page. One in three keeps both interfaces honest at a rate a party actually has:
#: phones use the page, tools and the SSE bridge's tests use the API, and SAPRS 10.2
#: promises the API is a first-class guest surface, not a debug back door.
API_SEARCH_EVERY: Final = 3

#: One queue-add in five arrives as a JSON `POST /api/v1/queue` instead of an HTMX
#: form. The confirmation a tool reads and the fragment a phone renders are two
#: responses to the same append (SAPRS 10.4's non-idempotence is a property of the
#: queue, not of the client), and the ledger must close under both.
API_QUEUE_EVERY: Final = 5

#: Per-guest-per-minute probabilities of the two stream faults SAPRS 14.13 names.
#: A reconnect is a phone walking into the garden; a pause is one that falls asleep
#: mid-song and wakes to a publisher that dropped frames (SAPRS 9.10).
RECONNECT_CHANCE = 0.02
PAUSE_CHANCE = 0.015


class ActionKind(StrEnum):
    """One guest-facing request the driver knows how to make, and how it is counted."""

    SEARCH_PAGE = "search-page"
    SEARCH_API = "search-api"
    BROWSE_ALBUM = "browse-album"
    BROWSE_ARTIST = "browse-artist"
    VIEW_UP_NEXT = "view-up-next"
    ARTWORK = "artwork"
    QUEUE_HTMX = "queue-htmx"
    QUEUE_API = "queue-api"


#: The queueing kinds, so the ledger can ask "was this action a request?" in one line.
QUEUE_KINDS: Final = frozenset({ActionKind.QUEUE_HTMX, ActionKind.QUEUE_API})


class OperatorKind(StrEnum):
    """What the administrative surface does on the schedule, as its routes do it."""

    PAGE_DASHBOARD = "dashboard"
    PAGE_QUEUE = "queue-page"
    SKIP = "skip"
    REMOVE = "remove"
    CLEAR = "clear"
    PAUSE_RESUME = "pause-resume"


class ChaosKind(StrEnum):
    """The SAPRS 14.13 faults a profile can ask for, at the minute it asks for them."""

    MPV_KILL = "mpv-kill"
    SSE_RECONNECT = "sse-reconnect"
    SSE_PAUSE = "sse-pause"


@dataclass(frozen=True, slots=True)
class CorpusAlbum:
    """One album as the party sees it: an id, a searchable title, tracks, a cover or not."""

    album_id: int
    title: str
    song_ids: tuple[int, ...]
    has_artwork: bool


@dataclass(frozen=True, slots=True)
class CorpusArtist:
    """One artist: an id and the exact name a search for them should return."""

    artist_id: int
    name: str


@dataclass(frozen=True, slots=True)
class PartyCorpus:
    """The built library, summarised once, as the only thing a plan may reach for.

    A plan built from ids it read out of a real `library.db` cannot name a song that
    does not exist; a plan built from "song ids are 1..15000" is one Builder ordering
    change away from a party of 404s. The summary is fetched by
    `party_sim.corpus_from`, through the same store the Server reads.
    """

    albums: tuple[CorpusAlbum, ...]
    artists: tuple[CorpusArtist, ...]
    songs: tuple[int, ...]

    def __post_init__(self) -> None:
        if not self.songs or not self.albums or not self.artists:
            raise ValueError("an empty corpus plans an empty party; build one")


@dataclass(frozen=True, slots=True)
class GuestAction:
    """One request one guest makes in one simulated minute.

    `expect` is the honesty field: for a search naming an album or artist, the exact
    title or name the answer must contain. A search nobody checked answered is
    #59's report paraphrasing a state it never examined, at guest scale.
    """

    guest: int
    minute: int
    kind: ActionKind
    subject: int = 0
    query: str = ""
    expect: str = ""
    song: int = 0


@dataclass(frozen=True, slots=True)
class OperatorAction:
    """One administrative action, at the minute the profile's rate put it."""

    minute: int
    kind: OperatorKind


@dataclass(frozen=True, slots=True)
class ChaosEvent:
    """One fault, on one guest's stream or on the engine, at a planned minute."""

    minute: int
    kind: ChaosKind
    guest: int = -1


@dataclass(frozen=True, slots=True)
class ConductorPolicy:
    """How the driver advances playback while a minute happens.

    A track ends when the conductor says so — the same decision
    `test_queue_and_playback.py` makes with `eof-reached` and a comment — and the
    conductor ends tracks until the queue is back to `low_watermark`, which is what
    keeps the party's queue the profile's size rather than a refusal wall. A real
    song lasts minutes; a simulated minute is a tick, and the ratio that makes the
    ledger interesting is one song per request, not one per hour.
    """

    seconds_per_tick: float = 1.0
    low_watermark: int = 1
    max_plays_per_minute: int = 1_000


@dataclass(frozen=True, slots=True)
class ExpectedCounts:
    """What the plan promises it contains, before anyone runs it."""

    searches: int
    api_searches: int
    browses: int
    artwork: int
    up_next: int
    queue_adds: int
    api_queue_adds: int
    reconnects: int
    pauses: int
    kills: int
    operator_actions: int

    @property
    def guest_requests(self) -> int:
        return self.searches + self.browses + self.queue_adds


@dataclass(frozen=True, slots=True)
class PartyPlan:
    """The whole party, as data."""

    profile_name: str
    guests: int
    minutes: int
    seed: int
    stream_clients: int
    actions: tuple[GuestAction, ...]
    operator: tuple[OperatorAction, ...]
    chaos: tuple[ChaosEvent, ...]
    conductor: ConductorPolicy
    expected: ExpectedCounts

    def actions_in(self, minute: int) -> tuple[GuestAction, ...]:
        return tuple(a for a in self.actions if a.minute == minute)

    def operator_in(self, minute: int) -> tuple[OperatorAction, ...]:
        return tuple(o for o in self.operator if o.minute == minute)

    def chaos_in(self, minute: int) -> tuple[ChaosEvent, ...]:
        return tuple(c for c in self.chaos if c.minute == minute)


def plan(
    profile: PartyProfile,
    corpus: PartyCorpus,
    *,
    minutes: int,
    seed: int,
    reconnect_chance: float = RECONNECT_CHANCE,
    pause_chance: float = PAUSE_CHANCE,
) -> PartyPlan:
    """Resolve a profile's rates into one frozen schedule.

    Args:
        profile: The SAPRS 14.12 party: rates per guest-minute, chaos flags, and the
            library shape the corpus is expected to have been built from.
        corpus: What the guests can actually ask for, read from the built library.
        minutes: How long to party. Normally `profile.duration_minutes`; a focused
            scenario passes fewer and the arithmetic in `expected` follows.
        seed: The one random stream's seed. Every ordering this plan has comes from it.
        reconnect_chance: Overridden only by the focused test that must have a
            reconnect in its first minute; the profile's intent is the default, and a
            scenario tuned to force a fault proves the detector, not the party.
        pause_chance: Same argument, for the dropped-frame sleep.

    Returns:
        A `PartyPlan` whose `expected` counts equal the profile's arithmetic exactly.

    Raises:
        ValueError: `minutes` is not positive, or the profile names a library bigger
            than the corpus it was handed (a plan that quietly under-fetches is the
            bug that check exists for).
    """

    if minutes < 1:
        raise ValueError("a party of zero minutes proves nothing; run at least one")
    if profile.library_songs > len(corpus.songs):
        raise ValueError(
            f"profile {profile.name} expects {profile.library_songs} songs, corpus has "
            f"{len(corpus.songs)} — the corpus fixture and the profile disagree"
        )
    if profile.library_albums > len(corpus.albums) or profile.library_artists > len(corpus.artists):
        raise ValueError(
            f"profile {profile.name} names a library bigger than the corpus: "
            f"{profile.library_albums} albums / {profile.library_artists} artists wanted, "
            f"{len(corpus.albums)} / {len(corpus.artists)} built"
        )

    rng = random.Random(seed)  # noqa: S311 - a seeded stream for reproducibility, nothing to do with secrets
    actions: list[GuestAction] = []
    chaos: list[ChaosEvent] = []

    for minute in range(1, minutes + 1):
        for guest in range(profile.guests):
            _plan_searches(actions, profile, corpus, guest, minute, rng=rng)
            _plan_browsing(actions, profile, corpus, guest, minute, rng=rng)
            _plan_queueing(actions, profile, corpus, guest, minute, rng=rng)
            _plan_streams(
                chaos,
                profile,
                guest,
                minute,
                rng=rng,
                reconnect_chance=reconnect_chance,
                pause_chance=pause_chance,
            )

    chaos.extend(_plan_kills(profile, minutes, rng))
    operator = _plan_operator(profile, minutes)

    counts = _counts(actions, operator, chaos)
    _assert_arithmetic(profile, minutes, counts)
    return PartyPlan(
        profile_name=profile.name,
        guests=profile.guests,
        minutes=minutes,
        seed=seed,
        stream_clients=profile.guests if profile.sse_clients == "all" else 0,
        actions=tuple(actions),
        operator=tuple(operator),
        chaos=tuple(chaos),
        conductor=ConductorPolicy(
            max_plays_per_minute=4 * profile.queue_adds_per_minute + 60,
        ),
        expected=counts,
    )


def _plan_searches(
    actions: list[GuestAction],
    profile: PartyProfile,
    corpus: PartyCorpus,
    guest: int,
    minute: int,
    *,
    rng: random.Random,
) -> None:
    """Type what a guest types: album names, artist names, and one word that is always there.

    The three-per-minute pattern (album, artist, "track") is the party the profile
    describes — people looking for something they have in mind — and the generic term
    keeps the widest FTS query in the mix, which is the one a 15,000-row index is
    actually slow at if it is slow anywhere.
    """

    for index in range(profile.searches_per_guest_per_minute):
        kind = (
            ActionKind.SEARCH_API
            if (guest + minute + index) % API_SEARCH_EVERY == 0
            else ActionKind.SEARCH_PAGE
        )
        pattern = index % 3
        if pattern == 0:
            album = corpus.albums[rng.randrange(len(corpus.albums))]
            actions.append(
                GuestAction(
                    guest,
                    minute,
                    kind,
                    subject=album.album_id,
                    query=album.title,
                    expect=album.title,
                )
            )
        elif pattern == 1:
            artist = corpus.artists[rng.randrange(len(corpus.artists))]
            actions.append(
                GuestAction(
                    guest,
                    minute,
                    kind,
                    subject=artist.artist_id,
                    query=artist.name,
                    expect=artist.name,
                )
            )
        else:
            actions.append(GuestAction(guest, minute, kind, query="track", expect="track"))


def _plan_browsing(
    actions: list[GuestAction],
    profile: PartyProfile,
    corpus: PartyCorpus,
    guest: int,
    minute: int,
    *,
    rng: random.Random,
) -> None:
    """Follow the paths SAPRS 9.5-9.9 names: an album page, an artist page, Up Next, a cover."""

    covered = tuple(album for album in corpus.albums if album.has_artwork) or corpus.albums
    cycle = (
        ActionKind.BROWSE_ALBUM,
        ActionKind.BROWSE_ARTIST,
        ActionKind.VIEW_UP_NEXT,
        ActionKind.BROWSE_ALBUM,
        ActionKind.ARTWORK,
    )
    for index in range(profile.browsing_per_guest_per_minute):
        kind = cycle[index % len(cycle)]
        if kind is ActionKind.BROWSE_ALBUM:
            album = corpus.albums[rng.randrange(len(corpus.albums))]
            actions.append(GuestAction(guest, minute, kind, subject=album.album_id))
        elif kind is ActionKind.BROWSE_ARTIST:
            artist = corpus.artists[rng.randrange(len(corpus.artists))]
            actions.append(GuestAction(guest, minute, kind, subject=artist.artist_id))
        elif kind is ActionKind.ARTWORK:
            covered_album = covered[rng.randrange(len(covered))]
            actions.append(GuestAction(guest, minute, kind, subject=covered_album.album_id))
        else:
            actions.append(GuestAction(guest, minute, kind))


def _plan_queueing(
    actions: list[GuestAction],
    profile: PartyProfile,
    corpus: PartyCorpus,
    guest: int,
    minute: int,
    *,
    rng: random.Random,
) -> None:
    """Ask for songs, uniformly over the library.

    Uniform, not popularity-weighted: a party of hits would concentrate the queue on
    a fraction of the corpus and leave 14,000 rows of the FTS and label join
    unexercised. Duplicates arise from the arithmetic (SAPRS 8.3 allows them, and at
    15,000 songs and 4,800 asks some do); no rule asks for them and none forbids them.
    """

    for index in range(profile.queue_adds_per_guest_per_minute):
        kind = (
            ActionKind.QUEUE_API
            if (guest * profile.queue_adds_per_guest_per_minute + index) % API_QUEUE_EVERY == 0
            else ActionKind.QUEUE_HTMX
        )
        actions.append(
            GuestAction(guest, minute, kind, song=corpus.songs[rng.randrange(len(corpus.songs))])
        )


def _plan_streams(
    chaos: list[ChaosEvent],
    profile: PartyProfile,
    guest: int,
    minute: int,
    *,
    rng: random.Random,
    reconnect_chance: float,
    pause_chance: float,
) -> None:
    """The phone faults, per guest per minute: a reconnect, or a sleep that loses frames.

    Guest 0 is the sentinel — the one connection the report counts frames on exactly —
    and it is never interrupted, which is why the draws happen before the guest check:
    the random stream must consume the same values whether or not this guest's fault
    lands, or every other guest's schedule would shift with the sentinel's luck.
    """

    reconnect = rng.random()
    pause = rng.random()
    if guest == 0 or profile.sse_clients == "none":
        return
    if profile.sse_reconnects and reconnect < reconnect_chance:
        chaos.append(ChaosEvent(minute, ChaosKind.SSE_RECONNECT, guest))
    if profile.client_disconnects and pause < pause_chance:
        chaos.append(ChaosEvent(minute, ChaosKind.SSE_PAUSE, guest))


def _plan_kills(profile: PartyProfile, minutes: int, rng: random.Random) -> list[ChaosEvent]:
    """The engine faults, spread over the night rather than stacked on one minute."""

    if profile.mpv_terminations <= 0:
        return []
    spread = max(2, minutes // 2)
    population = list(range(1, min(spread, minutes) + 1))
    chosen = sorted(rng.sample(population, k=min(len(population), profile.mpv_terminations)))
    return [ChaosEvent(minute, ChaosKind.MPV_KILL) for minute in chosen]


def _plan_operator(profile: PartyProfile, minutes: int) -> list[OperatorAction]:
    """The administrator's pattern: watching continuously, acting occasionally.

    The cadence mirrors `test_admin_in_the_room.py`'s constants (a skip every ~97
    requests, a removal every ~41) restated in minutes, because that file's argument
    is right — an operator notices things once or twice an hour, and an operator
    pressing a button every request is a test of a different job.
    """

    if not profile.admin_activity:
        return []
    actions: list[OperatorAction] = []
    for minute in range(1, minutes + 1):
        actions.append(OperatorAction(minute, OperatorKind.PAGE_DASHBOARD))
        if minute % 2 == 0:
            actions.append(OperatorAction(minute, OperatorKind.PAGE_QUEUE))
        if minute % 5 == 0:
            actions.append(OperatorAction(minute, OperatorKind.SKIP))
        if minute % 4 == 0:
            actions.append(OperatorAction(minute, OperatorKind.REMOVE))
        if minute % 9 == 0:
            actions.append(OperatorAction(minute, OperatorKind.PAUSE_RESUME))
    actions.append(OperatorAction(max(1, minutes // 2), OperatorKind.CLEAR))
    return actions


def _counts(
    actions: list[GuestAction], operator: list[OperatorAction], chaos: list[ChaosEvent]
) -> ExpectedCounts:
    kinds = [a.kind for a in actions]
    return ExpectedCounts(
        searches=kinds.count(ActionKind.SEARCH_PAGE) + kinds.count(ActionKind.SEARCH_API),
        api_searches=kinds.count(ActionKind.SEARCH_API),
        browses=(
            kinds.count(ActionKind.BROWSE_ALBUM)
            + kinds.count(ActionKind.BROWSE_ARTIST)
            + kinds.count(ActionKind.VIEW_UP_NEXT)
        ),
        artwork=kinds.count(ActionKind.ARTWORK),
        up_next=kinds.count(ActionKind.VIEW_UP_NEXT),
        queue_adds=kinds.count(ActionKind.QUEUE_HTMX) + kinds.count(ActionKind.QUEUE_API),
        api_queue_adds=kinds.count(ActionKind.QUEUE_API),
        reconnects=sum(1 for c in chaos if c.kind is ChaosKind.SSE_RECONNECT),
        pauses=sum(1 for c in chaos if c.kind is ChaosKind.SSE_PAUSE),
        kills=sum(1 for c in chaos if c.kind is ChaosKind.MPV_KILL),
        operator_actions=len(operator),
    )


def _assert_arithmetic(profile: PartyProfile, minutes: int, counts: ExpectedCounts) -> None:
    """The plan must contain exactly the party the profile asked for.

    Asserted as an internal invariant rather than trusted from the loops above,
    because this is the check that turns "the driver quietly ran half a party" into a
    named failure at plan time — the #59 lesson, applied before anything runs.
    """

    expected_searches = profile.searches_per_guest_per_minute * profile.guests * minutes
    expected_browses = profile.browsing_per_guest_per_minute * profile.guests * minutes
    expected_adds = profile.queue_adds_per_guest_per_minute * profile.guests * minutes
    problems = [
        f"{label}: planned {got}, profile asks {want}"
        for label, got, want in (
            ("searches", counts.searches, expected_searches),
            ("browses", counts.browses + counts.artwork, expected_browses),
            ("queue-adds", counts.queue_adds, expected_adds),
        )
        if got != want
    ]
    if problems:
        raise AssertionError("; ".join(problems))
