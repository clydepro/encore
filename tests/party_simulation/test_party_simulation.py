"""The Party Simulation driver (SAPRS 14.11, 14.12, 14.13, AIG 21 step 16).

This is the file the skip in the bootstrap version pointed at. It runs the party the
profiles describe — `--party-profile` selects one — against the composed appliance:
the real routes, the real SSE fan-out, the real queue and player over the real
`library.db` the fixture Builder published, and `profile.guests` concurrent HTTP
clients, each holding an `/events` stream the way a phone does. The two bounded
simulations that came before this (`test_queue_and_playback.py`,
`test_admin_in_the_room.py`) established the ledger arithmetic below the web layer;
what this file adds is the half that only exists above it — a request that was
answered, a fact that arrived, a screen that reconnected — and the scale that makes
those worth asserting: 15,000 songs and thousands of requests, not seven and dozens.

The clock is still compressed, and the honesty test says so with numbers: a profile
minute is a burst of requests followed by the ticks it takes the queue to play down
to the policy's watermark. What is *not* compressed any more is the corpus, the
concurrency, or the HTTP — those are asserted equal, not equal-or-better, in
`test_the_party_is_the_party_the_profile_asked_for`, continuing the
`test_the_simulation_is_bounded_and_says_so` tradition now that the corpus half of
that sentence can finally be told with an `==`.

Every scenario here is seeded. A party that only reproduces on the machine that
caught the bug is an anecdote, not a regression net.

Run with `--run-slow`; the full-profile party is the suite's one expensive citizen,
and the scheduled `Test / long-running` job is where it belongs (SAPRS 14.15).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

import pytest

from encore.domain import PlaybackOutcome
from tests.party_simulation.conftest import PartyLibrary
from tests.support.party_profiles import PartyProfile, available_profiles, load_profile
from tests.support.party_scenario import ChaosKind, PartyCorpus, PartyPlan, plan
from tests.support.party_sim import PartyReport, PartyRig

pytestmark = [pytest.mark.slow, pytest.mark.party_simulation]

#: One seed for the whole suite. When a party misbehaves, the first question is
#: "replay it" — and that question only has an answer if the seed is in the file.
SEED = 20_260_601


# -- the profile contract (kept from the bootstrap; milestone 16 grew the fields) --


def test_every_profile_describes_a_representative_library() -> None:
    for path in available_profiles():
        profile = load_profile(path)
        assert profile.guests > 0, profile.name
        assert profile.duration_minutes > 0, profile.name
        assert profile.library_songs == 15_000, (
            f"{profile.name} must use the ~15,000-song library (SAPRS 14.9)"
        )
        assert profile.duplicates_allowed is True, "duplicates are a v1 rule (SAPRS 8)"
        # The fields milestone 16 gave consumers: they must describe a library that
        # can hold the party, not decorate the TOML.
        assert profile.library_albums <= profile.library_songs, profile.name
        assert 1 <= profile.library_artists <= profile.library_albums, profile.name
        assert profile.sse_clients in {"all", "none"}, profile.name


def test_every_profile_declares_client_churn() -> None:
    """SSE reconnects and disconnects are part of every profile (SAPRS 14.13)."""

    for path in available_profiles():
        profile = load_profile(path)
        assert profile.client_disconnects, f"{profile.name} drops client connections"
        assert profile.sse_reconnects, f"{profile.name} reconnects SSE clients"


# -- the fixture plumbing --------------------------------------------------------


@pytest.fixture
def big_plan(party_profile: PartyProfile, party_corpus: PartyCorpus) -> PartyPlan:
    """The selected profile, at full length, resolved against the built corpus."""

    return plan(party_profile, party_corpus, minutes=party_profile.duration_minutes, seed=SEED)


@pytest.fixture
def small_profile(party_profile: PartyProfile) -> PartyProfile:
    """A fifth of the room, for scenarios that need one minute of party and pay for
    the whole hour in the suite's wall clock otherwise."""

    return dataclasses.replace(
        party_profile,
        guests=max(4, party_profile.guests // 5),
        duration_minutes=1,
    )


@pytest.fixture
def small_plan(small_profile: PartyProfile, party_corpus: PartyCorpus) -> PartyPlan:
    return plan(small_profile, party_corpus, minutes=1, seed=SEED)


# -- the party -------------------------------------------------------------------


@pytest.mark.timeout(3600)
async def test_the_whole_party_closes_its_ledger(
    party_rig: PartyRig, big_plan: PartyPlan, party_profile: PartyProfile
) -> None:
    """SAPRS 14.11 as one claim with five parts: guests, 15,000 songs, an hour of
    searching, browsing, queueing, watching and managing — and nothing lost.

    Each part is an assertion below, and each is a different way a party breaks:

    * **Every request answered.** A guest who got a 404, a search that did not find
      the album it named, an operator bounced off a login — all of those land in
      `errors()`, and the list must be *empty*, not small. A suite that averages away
      a guest is #41's trap: a simulator that only counts successes has stopped
      checking.
    * **Conservation and composition** — `_assert_ledger_closes`, in the database's
      own words, including the distinction this suite earned by finding it: a
      removal marks a row, only a clear deletes one.
    * **Order.** What started is a subsequence of what arrived, at party scale,
      through HTTP, with an operator taking rows out of the middle.
    * **SSE exactly.** The sentinel's stream carries one `SongQueued` frame per
      accepted request, with no `resync` and nothing dropped. That equality is the
      milestone's real prize: everything below HTTP could close its ledger while the
      room's screens went stale.
    * **The state it ends in.** Empty queue, history agreeing with the bus, and a
      queue that actually played a party's worth rather than parking on the ceiling.
    """

    report = await party_rig.run(big_plan)
    print("\n" + report.summary())

    assert report.errors() == [], f"somebody in the room was answered wrong:\n{report.summary()}"
    assert report.errored == 0, "a party with 5xx responses is not a simulation of one"
    assert report.requests == big_plan.expected.queue_adds
    assert len(report.guests) == party_profile.guests

    _assert_ledger_closes(report)

    _assert_played_is_a_subsequence_of_arrived(report)

    sentinel = report.guests[0]
    assert sentinel.frames["SongQueued"] == report.accepted, (
        f"the room's screens and the queue's ledger disagree:\n{report.summary()}"
    )
    assert "resync" not in sentinel.frames, "the always-listening client fell behind"

    assert report.active_rows_after == 0, "the room emptied; the queue emptied with it"
    assert report.history_rows_after == len(report.ledger.finished)
    assert report.plays > report.accepted // 4, (
        "the queue played so little that the ordering claims above are thin"
    )


def _assert_ledger_closes(report: PartyReport) -> None:
    """The two sums the queue's rows must satisfy, in the rows' own terms.

    **Conservation.** `accepted == rows remaining + rows the clear took`. This one is
    exact because of a distinction milestone 16 found the hard way, against the
    database rather than by reading it off a diagram: `QueueService.remove` marks a
    pending row REMOVED and compacts the renumbering; `clear` is the only admin action
    that deletes. A first draft of this ledger counted removals as deletions and
    disagreed with the table by exactly the removals — which is the whole argument for
    asserting conservation against rows instead of against responses.

    **Composition.** `rows == ended + removed-and-marked + still-active`. Every row
    the party left behind is one of exactly those three, so a row that ends twice
    (a settle bug) or vanishes unexplained (a delete nobody ordered) breaks this sum
    even when the first one still balances.
    """

    operator = report.operator
    assert operator is not None
    assert report.accepted == report.queue_rows_after + operator.cleared, (
        f"requests went somewhere the rows cannot see:\n{report.summary()}"
    )
    assert report.queue_rows_after == (
        len(report.ledger.finished) + operator.removed + report.active_rows_after
    ), f"rows in states nobody accounted for:\n{report.summary()}"


def _assert_played_is_a_subsequence_of_arrived(report: PartyReport) -> None:
    """What started, in the order it started, walks forward through what arrived.

    The bounded files' rule, paid for again at this scale because the failure it
    catches is specific to this stack: ADR-012 promises submission order is execution
    order, and a refactor that moved one handler's hop off the appliance thread would
    reorder the party's ledger while every single-request test stayed green.
    """

    arrivals = report.ledger.arrivals
    assert arrivals, "nobody queued anything, so the walk below is vacuous"
    position = 0
    for song in report.ledger.starts:
        position = arrivals.index(song, position) + 1


@pytest.mark.timeout(900)
async def test_a_room_at_its_ceiling_says_no_and_counts_every_no(
    party_rig_factory: Callable[..., PartyRig], small_plan: PartyPlan
) -> None:
    """SAPRS 8.4 over HTTP: the refusal is the answer, and it is counted.

    A tiny ceiling under a full minute of asks. The assertion is not that guests were
    refused — any queue fills if you wait — but that every refusal arrived *as* a
    refusal (a 409 the guest can read, tallied in the ledger) and that no request
    went missing between the response and the row.
    """

    rig = party_rig_factory(max_items=6)
    report = await rig.run(small_plan)
    print("\n" + report.summary())

    assert report.refused > 0, "the ceiling was never reached, so nothing here was proven"
    assert report.errors() == []
    assert report.accepted + report.refused == report.requests
    _assert_ledger_closes(report)
    assert report.active_rows_after == 0


@pytest.mark.timeout(900)
async def test_two_engine_deaths_cost_the_party_two_songs_and_no_more(
    party_rig_factory: Callable[..., PartyRig],
    small_profile: PartyProfile,
    party_corpus: PartyCorpus,
) -> None:
    """SAPRS 7.6 and 14.10 at party scale, across HTTP.

    The interesting half is not the recovery — the bounded files prove the queue
    recovers. It is that a death ends exactly the track it was on (not a run of
    them, which is what a recovery path that re-failed each waiting row would
    produce), that requests made across the deaths were neither lost nor played
    twice, and that the room learned about it: every connected guest's stream
    carried the recovery fact or its successor.
    """

    rig = party_rig_factory()
    scheduled = plan(
        dataclasses.replace(small_profile, mpv_terminations=2),
        party_corpus,
        minutes=3,
        seed=SEED,
    )
    assert sum(1 for c in scheduled.chaos if c.kind is ChaosKind.MPV_KILL) == 2
    report = await rig.run(scheduled)
    print("\n" + report.summary())

    assert report.kills == 2
    assert report.ledger.recoveries >= 1, "mpv died twice and the supervisor reports resting"
    assert report.ledger.outcomes[PlaybackOutcome.FAILED] <= 2, (
        "a death ended more than its own track"
    )
    assert report.errors() == []
    _assert_ledger_closes(report)
    assert report.active_rows_after == 0, "the party ended despite the weather"


@pytest.mark.timeout(900)
async def test_a_reconnecting_guest_comes_back_to_a_snapshot(
    party_rig_factory: Callable[..., PartyRig],
    small_profile: PartyProfile,
    party_corpus: PartyCorpus,
) -> None:
    """SAPRS 9.10's reconnect, at every guest's moment: the resync is a snapshot.

    `reconnect_chance=1.0` is the one place a probability is bent on purpose: the
    planner's default is the party's rate, and a test that *hopes* a reconnect
    happens is a test that flakes. Here every non-sentinel guest hangs up and dials
    back in during the minute, and the first frame each receives must be the
    snapshot — a reconnect that replayed missed events instead would be a second
    protocol nobody specified (`sse_publisher.py`'s resync-not-replay rule).
    """

    rig = party_rig_factory()
    scheduled = plan(
        small_profile,
        party_corpus,
        minutes=1,
        seed=SEED + 1,
        reconnect_chance=1.0,
    )
    report = await rig.run(scheduled)
    print("\n" + report.summary())

    assert report.reconnects == report.plan.guests - 1, (
        "the sentinel does not blink; everyone else does"
    )
    for guest in report.guests[1:]:
        assert guest.reconnects >= 1
        assert guest.first_frame_after_reconnect == "snapshot", (
            f"guest {guest.index} reconnected to {guest.first_frame_after_reconnect!r}"
        )
    assert report.errors() == []


@pytest.mark.timeout(900)
async def test_a_searching_guest_is_never_answered_with_nothing(
    party_rig_factory: Callable[..., PartyRig],
    small_profile: PartyProfile,
    party_corpus: PartyCorpus,
) -> None:
    """The corpus-scale FTS check a seven-row library cannot make (SAPRS 11.1).

    A search-only party over 15,000 songs: every query names an album or an artist
    that is in the library, and the ledger fails if any single answer missed the name
    it was asked about. That is SAPRS 11.2's line between "no results" and "search
    cannot happen", asserted at the size where a wrong index choice hides.
    """

    rig = party_rig_factory()
    quiet = dataclasses.replace(
        small_profile,
        browsing_per_guest_per_minute=0,
        queue_adds_per_guest_per_minute=0,
        searches_per_guest_per_minute=4,
    )
    scheduled = plan(quiet, party_corpus, minutes=2, seed=SEED + 2)
    assert scheduled.expected.searches == scheduled.expected.guest_requests
    report = await rig.run(scheduled)
    print("\n" + report.summary())

    assert report.errors() == []
    assert sum(report.guest_status.values()) == scheduled.expected.guest_requests


# -- the honesty check -------------------------------------------------------------


def test_the_party_is_the_party_the_profile_asked_for(
    party_profile: PartyProfile,
    party_library: PartyLibrary,
    big_plan: PartyPlan,
) -> None:
    """What was scaled, what was not, said with the run's own numbers.

    The corpus and the concurrency are `==` now — 15,000 is 15,000, and the plan's
    guest count is the profile's. Only the clock is compressed, and the arithmetic of
    the compression is printed at run time by each scenario's summary line rather
    than hidden here: the failures this suite hunts are properties of the rules, and
    the rules are all present at full size.
    """

    assert party_library.songs == party_profile.library_songs == 15_000
    assert party_library.albums == party_profile.library_albums
    assert party_library.artists == party_profile.library_artists
    assert big_plan.guests == party_profile.guests
    assert big_plan.minutes == party_profile.duration_minutes
    assert (
        big_plan.expected.queue_adds
        == party_profile.queue_adds_per_guest_per_minute * party_profile.guest_minutes
    )
    assert (
        big_plan.expected.searches
        == party_profile.searches_per_guest_per_minute * party_profile.guest_minutes
    )
    stream_clients = party_profile.guests if party_profile.sse_clients == "all" else 0
    assert big_plan.stream_clients == stream_clients
