"""The party scenario planner, alone (tests/support/party_scenario.py).

Fast by design: no appliance, no HTTP, no corpus build. These are the tests that run
in the default selection and keep the expensive party honest about the numbers it
claims — the planner's whole job is that *"2 per guest per minute" means twice per
guest-minute*, and a party suite that cannot check that sentence below its own cost
has made the #52 mistake with a bigger budget: scaled-up numbers nobody consumes.
"""

from __future__ import annotations

import dataclasses
from collections import Counter

import pytest

from tests.support.party_profiles import PartyProfile
from tests.support.party_scenario import (
    ActionKind,
    ChaosKind,
    CorpusAlbum,
    CorpusArtist,
    OperatorKind,
    PartyCorpus,
    PartyPlan,
    plan,
)

# A small but shaped corpus: 8 artists, 12 albums, 96 songs, every third album covered.
CORPUS = PartyCorpus(
    albums=tuple(
        CorpusAlbum(
            album_id=album + 1,
            title=f"Album {album:03d}",
            song_ids=tuple(a * 8 + track + 1 for track in range(8)),
            has_artwork=album % 3 == 0,
        )
        for a, album in enumerate(range(12))
    ),
    artists=tuple(CorpusArtist(artist_id=i + 1, name=f"Artist {i:02d}") for i in range(8)),
    songs=tuple(range(1, 97)),
)

PROFILE = PartyProfile(
    name="unit",
    description="a party for the planner's own tests",
    guests=6,
    duration_minutes=8,
    library_songs=96,
    library_artists=8,
    library_albums=12,
    searches_per_guest_per_minute=2,
    browsing_per_guest_per_minute=3,
    queue_adds_per_guest_per_minute=1,
    duplicates_allowed=True,
    sse_clients="all",
    admin_activity=True,
    mpv_terminations=3,
    client_disconnects=True,
    sse_reconnects=True,
)


def test_the_same_seed_describes_the_same_party() -> None:
    assert plan(PROFILE, CORPUS, minutes=8, seed=7) == plan(PROFILE, CORPUS, minutes=8, seed=7)
    assert plan(PROFILE, CORPUS, minutes=8, seed=7) != plan(PROFILE, CORPUS, minutes=8, seed=8)


def test_the_planned_counts_are_the_declared_rates_exactly() -> None:
    """Not at-least, not at-most. `2 per guest per minute` is 96 searches, or the
    profile's vocabulary is decorative."""

    scheduled = plan(PROFILE, CORPUS, minutes=8, seed=11)
    guest_minutes = PROFILE.guests * 8
    assert scheduled.expected.searches == 2 * guest_minutes
    assert scheduled.expected.browses + scheduled.expected.artwork == 3 * guest_minutes
    assert scheduled.expected.queue_adds == 1 * guest_minutes
    assert scheduled.expected.guest_requests == 6 * guest_minutes
    assert scheduled.expected.api_searches > 0, "the JSON search interface is in the plan"
    assert scheduled.expected.api_queue_adds > 0, (
        "both interfaces to the same queue must appear in the plan, not only HTMX's"
    )
    assert scheduled.expected.kills == 3
    # And every planned minute holds exactly the actions of its rate:
    kinds = Counter(a.kind for a in scheduled.actions)
    per_minute = kinds[ActionKind.SEARCH_PAGE] + kinds[ActionKind.SEARCH_API]
    assert per_minute == scheduled.expected.searches
    assert sum(len(scheduled.actions_in(minute)) for minute in range(1, 9)) == len(
        scheduled.actions
    )


def test_no_profile_field_is_decorative() -> None:
    """The #52 bug class, kept out of the party suite: each declared switch must
    actually move the plan, or a profile file can lie without anyone noticing."""

    quiet_streams = plan(
        dataclasses.replace(PROFILE, sse_clients="none"), CORPUS, minutes=8, seed=13
    )
    assert quiet_streams.stream_clients == 0
    assert quiet_streams.expected.reconnects == 0
    assert quiet_streams.expected.pauses == 0

    no_reconnects = plan(
        dataclasses.replace(PROFILE, sse_reconnects=False),
        CORPUS,
        minutes=8,
        seed=13,
        pause_chance=1.0,
    )
    assert no_reconnects.expected.reconnects == 0
    assert no_reconnects.expected.pauses == (PROFILE.guests - 1) * 8, (
        "disconnects are still declared; the pauses keep coming"
    )

    no_disconnects = plan(
        dataclasses.replace(PROFILE, client_disconnects=False),
        CORPUS,
        minutes=8,
        seed=13,
        pause_chance=1.0,
    )
    assert no_disconnects.expected.pauses == 0

    no_admin = plan(dataclasses.replace(PROFILE, admin_activity=False), CORPUS, minutes=8, seed=13)
    assert no_admin.operator == ()
    assert no_admin.expected.operator_actions == 0

    clean = plan(dataclasses.replace(PROFILE, mpv_terminations=0), CORPUS, minutes=8, seed=13)
    assert clean.expected.kills == 0
    assert not [c for c in clean.chaos if c.kind is ChaosKind.MPV_KILL]


def test_every_guest_action_names_something_that_is_in_the_corpus() -> None:
    scheduled = plan(PROFILE, CORPUS, minutes=8, seed=17)
    covered = {a.album_id for a in CORPUS.albums if a.has_artwork}
    album_titles = {a.title for a in CORPUS.albums}
    artist_names = {a.name for a in CORPUS.artists}
    for action in scheduled.actions:
        match action.kind:
            case ActionKind.QUEUE_HTMX | ActionKind.QUEUE_API:
                assert action.song in CORPUS.songs
            case ActionKind.SEARCH_PAGE | ActionKind.SEARCH_API:
                assert action.query in album_titles | artist_names | {"track"}
                assert action.expect == action.query
            case ActionKind.BROWSE_ALBUM | ActionKind.ARTWORK:
                assert action.subject in {a.album_id for a in CORPUS.albums}
                if action.kind is ActionKind.ARTWORK:
                    assert action.subject in covered, "artwork asks must not 404"
            case ActionKind.BROWSE_ARTIST:
                assert action.subject in {a.artist_id for a in CORPUS.artists}
            case ActionKind.VIEW_UP_NEXT:
                pass


def test_chaos_lands_in_the_first_half_and_the_sentinel_never_blinks() -> None:
    scheduled = plan(PROFILE, CORPUS, minutes=8, seed=19)
    kills = [c for c in scheduled.chaos if c.kind is ChaosKind.MPV_KILL]
    assert len(kills) == 3
    assert len({c.minute for c in kills}) == 3, "engine deaths stack on one minute"
    assert all(1 <= c.minute <= 4 for c in kills), (
        "all the weather should arrive before the midnight calm"
    )

    # With the chance bent to certainty, every guest but index 0 reconnects every minute.
    certain = plan(PROFILE, CORPUS, minutes=4, seed=23, reconnect_chance=1.0)
    assert certain.expected.reconnects == (PROFILE.guests - 1) * 4
    assert not [c for c in certain.chaos if c.guest == 0 and c.kind is ChaosKind.SSE_RECONNECT]
    assert {c.guest for c in certain.chaos if c.kind is ChaosKind.SSE_RECONNECT} == set(
        range(1, PROFILE.guests)
    )


def test_the_operator_keeps_the_shipped_cadence() -> None:
    """Dashboard every minute, queue page every other, a skip every fifth, a removal
    every fourth, pause/resume every ninth, and the midnight clear at the midpoint
    (`_plan_operator` — restating `test_admin_in_the_room.py`'s argument in minutes)."""

    scheduled = plan(PROFILE, CORPUS, minutes=8, seed=29)
    by_kind: dict[OperatorKind, list[int]] = {}
    for action in scheduled.operator:
        by_kind.setdefault(action.kind, []).append(action.minute)
    assert sorted(by_kind[OperatorKind.PAGE_DASHBOARD]) == list(range(1, 9))
    assert sorted(by_kind[OperatorKind.PAGE_QUEUE]) == [2, 4, 6, 8]
    assert sorted(by_kind[OperatorKind.SKIP]) == [5]
    assert sorted(by_kind[OperatorKind.REMOVE]) == [4, 8]
    assert sorted(by_kind[OperatorKind.CLEAR]) == [4]
    assert OperatorKind.PAUSE_RESUME not in by_kind, "no ninth minute in an eight-minute party"


def test_the_conductor_follows_the_shipped_policy() -> None:
    scheduled = plan(PROFILE, CORPUS, minutes=8, seed=31)
    assert scheduled.conductor.low_watermark == 1, "ADR-014's default: one song in flight"
    assert scheduled.conductor.max_plays_per_minute == 4 * PROFILE.queue_adds_per_minute + 60


def test_a_plan_cannot_be_built_larger_than_the_corpus_or_shorter_than_a_minute() -> None:
    with pytest.raises(ValueError, match="zero minutes"):
        plan(PROFILE, CORPUS, minutes=0, seed=37)
    with pytest.raises(ValueError, match="corpus has"):
        plan(dataclasses.replace(PROFILE, library_songs=97), CORPUS, minutes=1, seed=37)
    with pytest.raises(ValueError, match="bigger than the corpus"):
        plan(dataclasses.replace(PROFILE, library_albums=13), CORPUS, minutes=1, seed=37)


def test_an_empty_corpus_refuses_to_plan() -> None:
    with pytest.raises(ValueError, match="empty corpus"):
        plan(PROFILE, PartyCorpus(albums=(), artists=(), songs=()), minutes=1, seed=41)


def test_the_party_shrinks_by_the_minute_not_by_the_guest() -> None:
    """Focused scenarios pass `minutes` lower than the profile's; the arithmetic
    follows exactly, which is what lets a one-minute test claim a rate."""

    one_minute = plan(PROFILE, CORPUS, minutes=1, seed=43)
    assert one_minute.expected.guest_requests == PROFILE.guests * 6
    assert one_minute.minutes == 1
    assert one_minute.guests == PROFILE.guests
    assert one_minute.profile_name == "unit"
    assert isinstance(one_minute, PartyPlan)
